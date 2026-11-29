"""Authenticated, tenant-scoped task intake API.

This API records customer requests only. Durable queueing and agent execution
are deliberately not implied or implemented by this module.
"""

from __future__ import annotations

import os
from decimal import Decimal, InvalidOperation
from typing import Any, Literal
from urllib.parse import urlparse
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, Field, field_validator

from api.auth import AuthenticatedUser, require_authenticated_user

router = APIRouter(prefix="/v1/organizations/{organization_id}/tasks", tags=["tasks"])

Department = Literal["media", "tenders", "finance", "business", "pentester", "technical", "audit"]


class CreateTaskRequest(BaseModel):
    title: str = Field(min_length=3, max_length=160)
    description: str = Field(min_length=10, max_length=12000)
    requested_departments: list[Department] = Field(default_factory=list, max_length=7)

    @field_validator("title", "description")
    @classmethod
    def reject_blank_text(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("This field cannot be blank.")
        return normalized

    @field_validator("requested_departments")
    @classmethod
    def reject_duplicate_departments(cls, value: list[Department]) -> list[Department]:
        if len(value) != len(set(value)):
            raise ValueError("Departments must not contain duplicates.")
        return value


def _supabase_base_url() -> str:
    base_url = os.getenv("SUPABASE_URL", "").strip().rstrip("/")
    parsed = urlparse(base_url)
    try:
        parsed.port
    except ValueError as exc:
        raise HTTPException(status_code=503, detail="Task service is not configured.") from exc
    if (
        parsed.scheme != "https"
        or not parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or parsed.path not in ("", "/")
    ):
        raise HTTPException(status_code=503, detail="Task service is not configured.")
    return base_url


async def _supabase_request(
    request: Request,
    user: AuthenticatedUser,
    method: str,
    path: str,
    *,
    params: dict[str, str] | None = None,
    json_body: dict[str, Any] | None = None,
    prefer: str | None = None,
) -> Any:
    if not user.access_token or not user.publishable_key:
        raise HTTPException(status_code=503, detail="Task service is not configured.")

    headers = {
        "apikey": user.publishable_key,
        "Authorization": f"Bearer {user.access_token}",
        "Accept": "application/json",
    }
    if prefer:
        headers["Prefer"] = prefer

    try:
        async with httpx.AsyncClient(
            base_url=_supabase_base_url(),
            timeout=httpx.Timeout(8.0, connect=3.0),
            transport=getattr(request.app.state, "supabase_tasks_transport", None),
        ) as client:
            response = await client.request(
                method, path, params=params, json=json_body, headers=headers
            )
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=503, detail="Task service is temporarily unavailable.") from exc

    if response.status_code in (401, 403):
        raise HTTPException(status_code=401, detail="The authenticated session is no longer valid.")
    if response.status_code < 200 or response.status_code >= 300:
        # Do not forward provider response bodies, SQL errors, or submitted data.
        raise HTTPException(status_code=503, detail="Task service could not complete the request.")
    if response.status_code == 204 or not response.content:
        return None
    try:
        return response.json()
    except ValueError as exc:
        raise HTTPException(status_code=503, detail="Task service returned an invalid response.") from exc


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_task(
    organization_id: UUID,
    payload: CreateTaskRequest,
    request: Request,
    response: Response,
    idempotency_key: str = Header(..., alias="Idempotency-Key", min_length=16, max_length=128, pattern=r"^[A-Za-z0-9._:-]+$"),
    user: AuthenticatedUser = Depends(require_authenticated_user),
) -> dict[str, Any]:
    """Create a tenant task once per caller-supplied idempotency key."""
    rows = await _supabase_request(
        request, user, "POST", "/rest/v1/rpc/create_organization_task",
        json_body={
            "p_organization_id": str(organization_id),
            "p_title": payload.title,
            "p_description": payload.description,
            "p_requested_departments": payload.requested_departments,
            "p_idempotency_key": idempotency_key,
        },
    )
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        raise HTTPException(status_code=503, detail="Task service returned an invalid response.")
    row = rows[0]
    quota_code = row.get("quota_code")
    if quota_code is not None:
        quota_messages = {
            "MONTHLY_TASK_LIMIT": (429, "Monthly task limit reached. Upgrade your plan or wait for the next billing period."),
            "ACTIVE_TASK_LIMIT": (429, "Your plan's concurrent task limit has been reached. Wait for an active task to finish."),
            "SUBSCRIPTION_INACTIVE": (402, "Your subscription is inactive or its billing period has expired."),
            "MONTHLY_AI_BUDGET_LIMIT": (429, "Your organization's estimated monthly AI cost budget has been reached. Wait for the next billing period or upgrade your plan."),
            "UNPRICED_AI_USAGE_REVIEW": (503, "New tasks are paused because some AI usage has no verified model price. Contact support or wait for pricing review."),
        }
        quota_response = quota_messages.get(str(quota_code))
        if quota_response is None:
            raise HTTPException(status_code=503, detail="Task service returned an invalid quota status.")
        raise HTTPException(status_code=quota_response[0], detail=quota_response[1])
    if not isinstance(row.get("id"), str) or not isinstance(row.get("replayed"), bool):
        raise HTTPException(status_code=503, detail="Task service returned an invalid response.")
    replayed = row["replayed"]
    if replayed:
        response.status_code = status.HTTP_200_OK
    return {
        "task": {
            "id": row["id"],
            "organization_id": row.get("organization_id"),
            "title": row.get("title"),
            "requested_departments": row.get("requested_departments", []),
            "status": row.get("status"),
            "created_at": row.get("created_at"),
        },
        "execution": "not_started" if row.get("status") == "submitted" else "already_recorded",
        "idempotent_replay": replayed,
    }

@router.get("/{task_id}/result")
async def get_task_result(
    organization_id: UUID,
    task_id: UUID,
    request: Request,
    user: AuthenticatedUser = Depends(require_authenticated_user),
) -> dict[str, Any]:
    """Return a task result only when RLS confirms organization membership."""
    rows = await _supabase_request(
        request,
        user,
        "GET",
        "/rest/v1/organization_tasks",
        params={
            "select": "id,status,result,error_code",
            "organization_id": f"eq.{organization_id}",
            "id": f"eq.{task_id}",
            "limit": "1",
        },
    )
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise HTTPException(status_code=503, detail="Task service returned an invalid response.")
    if not rows:
        # Do not disclose whether a task exists in another organization.
        raise HTTPException(status_code=404, detail="Task was not found.")

    row = rows[0]
    task_status = row.get("status")
    if task_status == "completed":
        result = row.get("result")
        if not isinstance(result, dict):
            raise HTTPException(status_code=503, detail="Task result is not available.")
        return {
            "task_id": row["id"],
            "status": task_status,
            "result": result,
            "error_code": None,
        }

    return {
        "task_id": row["id"],
        "status": task_status,
        "result": None,
        "error_code": row.get("error_code") if task_status == "failed" else None,
    }


@router.delete("/{task_id}")
async def cancel_task(
    organization_id: UUID,
    task_id: UUID,
    request: Request,
    user: AuthenticatedUser = Depends(require_authenticated_user),
) -> dict[str, Any]:
    """Cancel a task only while it is still waiting to be claimed."""
    result = await _supabase_request(
        request,
        user,
        "POST",
        "/rest/v1/rpc/cancel_organization_task",
        json_body={
            "p_organization_id": str(organization_id),
            "p_task_id": str(task_id),
        },
    )
    if result == "NOT_FOUND":
        raise HTTPException(status_code=404, detail="Task was not found.")
    if result == "ALREADY_RUNNING":
        raise HTTPException(status_code=409, detail="Task is already running and cannot be cancelled.")
    if result == "ALREADY_FINISHED":
        raise HTTPException(status_code=409, detail="Task has already finished and cannot be cancelled.")
    if result == "cancelled":
        return {"status": "cancelled", "already_cancelled": False}
    if result == "ALREADY_CANCELLED":
        return {"status": "cancelled", "already_cancelled": True}
    raise HTTPException(status_code=503, detail="Task service returned an invalid response.")


@router.get("/usage")
async def get_organization_usage(
    organization_id: UUID,
    request: Request,
    limit: int = Query(default=1000, ge=1, le=1000),
    user: AuthenticatedUser = Depends(require_authenticated_user),
) -> dict[str, Any]:
    """Return token totals visible to the caller through organization RLS."""
    rows = await _supabase_request(
        request,
        user,
        "GET",
        "/rest/v1/organization_task_usage_events",
        params={
            "select": "provider,model,agent,prompt_tokens,completion_tokens,total_tokens,cost_usd,created_at,task_id",
            "organization_id": f"eq.{organization_id}",
            "order": "created_at.desc",
            "limit": str(limit),
        },
    )
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise HTTPException(status_code=503, detail="Usage service returned an invalid response.")

    total_prompt = 0
    total_completion = 0
    total_tokens = 0
    by_provider: dict[str, dict[str, int]] = {}
    by_agent: dict[str, dict[str, int]] = {}
    total_cost = Decimal("0")
    priced_event_count = 0
    unpriced_event_count = 0
    for row in rows:
        try:
            prompt = int(row["prompt_tokens"])
            completion = int(row["completion_tokens"])
            total = int(row["total_tokens"])
        except (KeyError, TypeError, ValueError):
            raise HTTPException(status_code=503, detail="Usage service returned invalid token counts.")
        if min(prompt, completion, total) < 0 or total < prompt + completion:
            raise HTTPException(status_code=503, detail="Usage service returned invalid token counts.")
        provider = str(row.get("provider") or "unknown")
        bucket = by_provider.setdefault(provider, {
            "requests": 0, "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0
        })
        bucket["requests"] += 1
        bucket["prompt_tokens"] += prompt
        bucket["completion_tokens"] += completion
        bucket["total_tokens"] += total
        agent = str(row.get("agent") or "agent")
        agent_bucket = by_agent.setdefault(agent, {
            "requests": 0, "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0
        })
        agent_bucket["requests"] += 1
        agent_bucket["prompt_tokens"] += prompt
        agent_bucket["completion_tokens"] += completion
        agent_bucket["total_tokens"] += total
        total_prompt += prompt
        total_completion += completion
        total_tokens += total
        raw_cost = row.get("cost_usd")
        if raw_cost is None:
            unpriced_event_count += 1
        else:
            try:
                event_cost = Decimal(str(raw_cost))
            except (InvalidOperation, ValueError):
                raise HTTPException(status_code=503, detail="Usage service returned an invalid cost.")
            if not event_cost.is_finite() or event_cost < 0:
                raise HTTPException(status_code=503, detail="Usage service returned an invalid cost.")
            total_cost += event_cost
            priced_event_count += 1

    truncated = len(rows) == limit
    cost_complete = unpriced_event_count == 0 and not truncated
    return {
        "organization_id": str(organization_id),
        "event_count": len(rows),
        "truncated": truncated,
        "totals": {
            "prompt_tokens": total_prompt,
            "completion_tokens": total_completion,
            "total_tokens": total_tokens,
        },
        "by_provider": by_provider,
        "by_agent": by_agent,
        "priced_event_count": priced_event_count,
        "unpriced_event_count": unpriced_event_count,
        "cost_complete": cost_complete,
        "cost_basis": "published_token_list_price_estimate",
        "cost_usd": format(total_cost, ".12f") if cost_complete else None,
        "cost_note": (
            "Estimated from published token list prices; provider invoices may differ due to discounts, caching, taxes, or non-token services."
            if cost_complete
            else (
                "Usage history reached the requested event limit; total monetary cost may be incomplete."
                if truncated
                else "Some provider/model combinations have no verified price; total monetary cost is incomplete."
            )
        ),
    }


@router.get("")
async def list_tasks(
    organization_id: UUID,
    request: Request,
    limit: int = Query(default=50, ge=1, le=100),
    user: AuthenticatedUser = Depends(require_authenticated_user),
) -> dict[str, Any]:
    """List task records visible to the caller through PostgreSQL RLS."""
    rows = await _supabase_request(
        request,
        user,
        "GET",
        "/rest/v1/organization_tasks",
        params={
            "select": "id,organization_id,created_by,title,description,requested_departments,status,created_at,updated_at",
            "organization_id": f"eq.{organization_id}",
            "order": "created_at.desc",
            "limit": str(limit),
        },
    )
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise HTTPException(status_code=503, detail="Task service returned an invalid response.")
    return {"tasks": rows}
