"""Authenticated, tenant-scoped organization and membership API."""

from __future__ import annotations

import os
from decimal import Decimal, InvalidOperation
from typing import Any, Literal
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field

from api.auth import AuthenticatedUser, require_authenticated_user

router = APIRouter(prefix="/v1/organizations", tags=["organizations"])


class CreateOrganizationRequest(BaseModel):
    name: str = Field(min_length=2, max_length=120)


class UpdateMemberRoleRequest(BaseModel):
    role: Literal["admin", "member"]


def _supabase_config() -> tuple[str, str]:
    base_url = os.getenv("SUPABASE_URL", "").strip().rstrip("/")
    parsed = httpx.URL(base_url)
    if parsed.scheme != "https" or not parsed.host or parsed.path not in ("", "/"):
        raise HTTPException(status_code=503, detail="Organization service is not configured.")
    return base_url, ""


async def _request_supabase(
    request: Request,
    user: AuthenticatedUser,
    method: str,
    path: str,
    *,
    params: dict[str, str] | None = None,
    json_body: dict[str, Any] | None = None,
) -> Any:
    base_url, _ = _supabase_config()
    if not user.access_token or not user.publishable_key:
        raise HTTPException(status_code=503, detail="Organization service is not configured.")

    try:
        async with httpx.AsyncClient(
            base_url=base_url,
            timeout=httpx.Timeout(8.0, connect=3.0),
            transport=getattr(request.app.state, "supabase_transport", None),
        ) as client:
            response = await client.request(
                method,
                path,
                params=params,
                json=json_body,
                headers={
                    "apikey": user.publishable_key,
                    "Authorization": f"Bearer {user.access_token}",
                    "Accept": "application/json",
                },
            )
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=503, detail="Organization service is temporarily unavailable.") from exc

    if response.status_code in (401, 403):
        raise HTTPException(status_code=401, detail="The authenticated session is no longer valid.")
    if response.status_code < 200 or response.status_code >= 300:
        raise HTTPException(status_code=503, detail="Organization service rejected the request.")
    if response.status_code == 204 or not response.content:
        return None

    try:
        return response.json()
    except ValueError as exc:
        raise HTTPException(status_code=503, detail="Organization service returned an invalid response.") from exc


@router.get("")
async def list_organizations(
    request: Request,
    user: AuthenticatedUser = Depends(require_authenticated_user),
) -> dict[str, Any]:
    """List only organizations visible through the caller's database RLS policies."""
    rows = await _request_supabase(
        request,
        user,
        "GET",
        "/rest/v1/organizations",
        params={"select": "id,name,created_at", "order": "created_at.asc"},
    )
    if not isinstance(rows, list):
        raise HTTPException(status_code=503, detail="Organization service returned an invalid response.")
    return {"organizations": rows}


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_organization(
    payload: CreateOrganizationRequest,
    request: Request,
    user: AuthenticatedUser = Depends(require_authenticated_user),
) -> dict[str, str]:
    """Create an organization; ownership is derived by PostgreSQL from auth.uid()."""
    name = payload.name.strip()
    if not 2 <= len(name) <= 120:
        raise HTTPException(status_code=422, detail="Organization name must be 2 to 120 characters.")

    organization_id = await _request_supabase(
        request,
        user,
        "POST",
        "/rest/v1/rpc/create_organization",
        json_body={"organization_name": name},
    )
    if not isinstance(organization_id, str) or not organization_id:
        raise HTTPException(status_code=503, detail="Organization service returned an invalid response.")
    return {"organization_id": organization_id}


@router.get("/{organization_id}/subscription")
async def get_organization_subscription(
    organization_id: UUID,
    request: Request,
    user: AuthenticatedUser = Depends(require_authenticated_user),
) -> dict[str, Any]:
    """Return the caller-visible plan and current task quota usage."""
    subscriptions = await _request_supabase(
        request,
        user,
        "GET",
        "/rest/v1/organization_subscriptions",
        params={
            "select": "organization_id,plan_code,status,current_period_start,current_period_end,billing_customer_id",
            "organization_id": f"eq.{organization_id}",
            "limit": "1",
        },
    )
    if not isinstance(subscriptions, list) or any(not isinstance(row, dict) for row in subscriptions):
        raise HTTPException(status_code=503, detail="Subscription service returned an invalid response.")
    if not subscriptions:
        raise HTTPException(status_code=404, detail="Organization subscription was not found.")
    subscription = subscriptions[0]

    plans = await _request_supabase(
        request,
        user,
        "GET",
        "/rest/v1/ai_subscription_plans",
        params={
            "select": "plan_code,display_name,monthly_price_usd,monthly_task_limit,concurrent_task_limit,sales_enabled,monthly_ai_budget_usd",
            "plan_code": f"eq.{subscription.get('plan_code')}",
            "limit": "1",
        },
    )
    if not isinstance(plans, list) or len(plans) != 1 or not isinstance(plans[0], dict):
        raise HTTPException(status_code=503, detail="Subscription plan is not available.")
    plan = plans[0]

    tasks = await _request_supabase(
        request,
        user,
        "GET",
        "/rest/v1/organization_tasks",
        params={
            "select": "id,status",
            "organization_id": f"eq.{organization_id}",
            "created_at": f"gte.{subscription.get('current_period_start')}",
            "and": f"(created_at.lt.{subscription.get('current_period_end')})",
            "limit": "5000",
        },
    )
    if not isinstance(tasks, list) or any(not isinstance(row, dict) for row in tasks):
        raise HTTPException(status_code=503, detail="Task quota service returned an invalid response.")

    monthly_ai_budget = plan.get("monthly_ai_budget_usd")
    monthly_ai_cost = Decimal("0")
    unpriced_usage_count = 0
    monthly_ai_cost_complete = False
    if monthly_ai_budget is not None:
        try:
            budget_value = Decimal(str(monthly_ai_budget))
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise HTTPException(status_code=503, detail="Subscription plan has an invalid AI budget.") from exc
        if not budget_value.is_finite() or budget_value < 0:
            raise HTTPException(status_code=503, detail="Subscription plan has an invalid AI budget.")

        usage_rows = await _request_supabase(
            request,
            user,
            "GET",
            "/rest/v1/organization_task_usage_events",
            params={
                "select": "cost_usd",
                "organization_id": f"eq.{organization_id}",
                "created_at": f"gte.{subscription.get('current_period_start')}",
                "and": f"(created_at.lt.{subscription.get('current_period_end')})",
                "order": "created_at.desc",
                "limit": "1000",
            },
        )
        if not isinstance(usage_rows, list) or any(not isinstance(row, dict) for row in usage_rows):
            raise HTTPException(status_code=503, detail="AI usage budget service returned an invalid response.")
        for usage_row in usage_rows:
            raw_cost = usage_row.get("cost_usd")
            if raw_cost is None:
                unpriced_usage_count += 1
                continue
            try:
                event_cost = Decimal(str(raw_cost))
            except (InvalidOperation, TypeError, ValueError) as exc:
                raise HTTPException(status_code=503, detail="AI usage budget service returned an invalid cost.") from exc
            if not event_cost.is_finite() or event_cost < 0:
                raise HTTPException(status_code=503, detail="AI usage budget service returned an invalid cost.")
            monthly_ai_cost += event_cost
        monthly_ai_cost_complete = len(usage_rows) < 1000 and unpriced_usage_count == 0
        plan["monthly_ai_budget_usd"] = format(budget_value, ".2f")

    monthly_limit = int(plan["monthly_task_limit"])
    concurrent_limit = int(plan["concurrent_task_limit"])
    active_count = sum(1 for row in tasks if row.get("status") in {"submitted", "queued", "running"})
    used_count = len(tasks)
    return {
        "organization_id": str(organization_id),
        "subscription": subscription,
        "plan": plan,
        "has_billing_customer": bool(subscription.get("billing_customer_id")),
        "usage": {
            "monthly_tasks_used": used_count,
            "monthly_tasks_remaining": max(0, monthly_limit - used_count),
            "monthly_task_limit": monthly_limit,
            "active_tasks": active_count,
            "concurrent_task_limit": concurrent_limit,
            "truncated": len(tasks) == 5000,
            "monthly_ai_budget_usd": (
                format(budget_value, ".2f") if monthly_ai_budget is not None else None
            ),
            "monthly_ai_cost_complete": monthly_ai_cost_complete,
            "monthly_ai_cost_usd": (
                format(monthly_ai_cost, ".4f") if monthly_ai_cost_complete else None
            ),
            "monthly_ai_unpriced_events": unpriced_usage_count,
            "monthly_ai_budget_remaining_usd": (
                format(max(Decimal("0"), budget_value - monthly_ai_cost), ".2f")
                if monthly_ai_budget is not None and monthly_ai_cost_complete
                else None
            ),
        },
    }


@router.get("/{organization_id}/members")
async def list_organization_members(
    organization_id: UUID,
    request: Request,
    user: AuthenticatedUser = Depends(require_authenticated_user),
) -> dict[str, Any]:
    """List only member rows visible to this user through the database RLS policy."""
    rows = await _request_supabase(
        request,
        user,
        "GET",
        "/rest/v1/organization_memberships",
        params={
            "select": "organization_id,user_id,role,status,created_at",
            "organization_id": f"eq.{organization_id}",
            "order": "created_at.asc",
        },
    )
    if not isinstance(rows, list):
        raise HTTPException(status_code=503, detail="Organization service returned an invalid response.")
    return {"members": rows}


@router.patch("/{organization_id}/members/{member_user_id}/role")
async def update_member_role(
    organization_id: UUID,
    member_user_id: UUID,
    payload: UpdateMemberRoleRequest,
    request: Request,
    user: AuthenticatedUser = Depends(require_authenticated_user),
) -> dict[str, str]:
    """Change a member's role through an owner-only, database-authorized RPC."""
    result = await _request_supabase(
        request,
        user,
        "POST",
        "/rest/v1/rpc/update_organization_member_role",
        json_body={
            "target_organization_id": str(organization_id),
            "target_user_id": str(member_user_id),
            "new_role": payload.role,
        },
    )
    if result is not None:
        raise HTTPException(status_code=503, detail="Organization service returned an invalid response.")
    return {"status": "updated"}


@router.delete("/{organization_id}/members/{member_user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_organization_member(
    organization_id: UUID,
    member_user_id: UUID,
    request: Request,
    user: AuthenticatedUser = Depends(require_authenticated_user),
) -> Response:
    """Remove a member through an owner/admin-authorized, database-side RPC."""
    result = await _request_supabase(
        request,
        user,
        "POST",
        "/rest/v1/rpc/remove_organization_member",
        json_body={
            "target_organization_id": str(organization_id),
            "target_user_id": str(member_user_id),
        },
    )
    if result is not None:
        raise HTTPException(status_code=503, detail="Organization service returned an invalid response.")
    return Response(status_code=status.HTTP_204_NO_CONTENT)
