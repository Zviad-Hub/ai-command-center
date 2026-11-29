"""Authenticated, tenant-scoped organization API."""

from __future__ import annotations

import os
from typing import Any

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field

from api.auth import AuthenticatedUser, require_authenticated_user

router = APIRouter(prefix="/v1/organizations", tags=["organizations"])


class CreateOrganizationRequest(BaseModel):
    name: str = Field(min_length=2, max_length=120)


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
