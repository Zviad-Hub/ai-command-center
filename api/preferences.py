"""Authenticated per-user department notification preferences."""

from __future__ import annotations

import os
from typing import Any, Literal
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, field_validator

from api.auth import AuthenticatedUser, require_authenticated_user

router = APIRouter(
    prefix="/v1/organizations/{organization_id}/preferences",
    tags=["preferences"],
)

Department = Literal[
    "media", "tenders", "finance", "business", "pentester", "technical", "audit"
]


class UpdatePreferencesRequest(BaseModel):
    interested_departments: list[Department] = Field(default_factory=list, max_length=7)
    notifications_enabled: bool = True
    daily_reports_enabled: bool = False

    @field_validator("interested_departments")
    @classmethod
    def reject_duplicates(cls, value: list[str]) -> list[str]:
        if len(value) != len(set(value)):
            raise ValueError("Departments must not contain duplicates.")
        return value


def _base_url() -> str:
    value = os.getenv("SUPABASE_URL", "").strip().rstrip("/")
    parsed = httpx.URL(value)
    if parsed.scheme != "https" or not parsed.host or parsed.path not in ("", "/"):
        raise HTTPException(status_code=503, detail="Preferences service is not configured.")
    return value


async def _supabase(
    request: Request,
    user: AuthenticatedUser,
    method: str,
    path: str,
    *,
    params: dict[str, str] | None = None,
    body: dict[str, Any] | None = None,
    prefer: str | None = None,
) -> Any:
    if not user.access_token or not user.publishable_key:
        raise HTTPException(status_code=503, detail="Preferences service is not configured.")
    headers = {
        "apikey": user.publishable_key,
        "Authorization": f"Bearer {user.access_token}",
        "Accept": "application/json",
    }
    if prefer:
        headers["Prefer"] = prefer
    try:
        async with httpx.AsyncClient(
            base_url=_base_url(),
            timeout=httpx.Timeout(8.0, connect=3.0),
            transport=getattr(request.app.state, "supabase_preferences_transport", None),
        ) as client:
            response = await client.request(
                method, path, params=params, json=body, headers=headers
            )
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=503, detail="Preferences service is temporarily unavailable.") from exc
    if response.status_code in (401, 403):
        raise HTTPException(status_code=401, detail="The authenticated session is no longer valid.")
    if response.status_code < 200 or response.status_code >= 300:
        raise HTTPException(status_code=503, detail="Preferences could not be saved.")
    if response.status_code == 204 or not response.content:
        return None
    try:
        return response.json()
    except ValueError as exc:
        raise HTTPException(status_code=503, detail="Preferences service returned an invalid response.") from exc


@router.get("")
async def get_preferences(
    organization_id: UUID,
    request: Request,
    user: AuthenticatedUser = Depends(require_authenticated_user),
) -> dict[str, Any]:
    rows = await _supabase(
        request, user, "GET", "/rest/v1/organization_member_preferences",
        params={
            "select": "interested_departments,notifications_enabled,daily_reports_enabled,updated_at",
            "organization_id": f"eq.{organization_id}",
            "user_id": f"eq.{user.id}",
            "limit": "1",
        },
    )
    if not isinstance(rows, list):
        raise HTTPException(status_code=503, detail="Preferences service returned an invalid response.")
    if not rows:
        return {
            "interested_departments": [],
            "notifications_enabled": True,
            "daily_reports_enabled": False,
            "configured": False,
        }
    row = rows[0]
    return {
        "interested_departments": row.get("interested_departments") or [],
        "notifications_enabled": bool(row.get("notifications_enabled", True)),
        "daily_reports_enabled": bool(row.get("daily_reports_enabled", False)),
        "configured": True,
        "updated_at": row.get("updated_at"),
    }


@router.put("")
async def update_preferences(
    organization_id: UUID,
    payload: UpdatePreferencesRequest,
    request: Request,
    user: AuthenticatedUser = Depends(require_authenticated_user),
) -> dict[str, Any]:
    rows = await _supabase(
        request, user, "POST", "/rest/v1/organization_member_preferences",
        params={"on_conflict": "organization_id,user_id"},
        body={
            "organization_id": str(organization_id),
            "user_id": user.id,
            "interested_departments": payload.interested_departments,
            "notifications_enabled": payload.notifications_enabled,
            "daily_reports_enabled": payload.daily_reports_enabled,
        },
        prefer="resolution=merge-duplicates,return=representation",
    )
    if not isinstance(rows, list) or len(rows) != 1:
        raise HTTPException(status_code=503, detail="Preferences service returned an invalid response.")
    row = rows[0]
    return {
        "interested_departments": row.get("interested_departments") or [],
        "notifications_enabled": bool(row.get("notifications_enabled", True)),
        "daily_reports_enabled": bool(row.get("daily_reports_enabled", False)),
        "configured": True,
        "updated_at": row.get("updated_at"),
    }
