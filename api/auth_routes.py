"""Supabase Auth endpoints proxied without exposing provider secrets."""

from __future__ import annotations

import os
import re
from typing import Any
from urllib.parse import urlencode, urlparse

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field

from api.auth import AuthenticatedUser, require_authenticated_user

router = APIRouter(prefix="/v1/auth", tags=["authentication"])

_EMAIL = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")


class CredentialsRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=8, max_length=128)


class RefreshRequest(BaseModel):
    refresh_token: str = Field(min_length=20, max_length=8192)


class RecoveryRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254)


class VerifyAuthRequest(BaseModel):
    token_hash: str = Field(min_length=8, max_length=512, pattern=r"^[A-Za-z0-9._~-]+$")
    type: str = Field(pattern=r"^(recovery|signup)$")


class PasswordUpdateRequest(BaseModel):
    password: str = Field(min_length=8, max_length=128)


def _auth_redirect_url() -> str:
    value = os.getenv("AUTH_REDIRECT_URL", "").strip()
    parsed = urlparse(value)
    try:
        parsed.port
    except ValueError as exc:
        raise HTTPException(status_code=503, detail="Authentication redirect is not configured.") from exc
    local_http = parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1", "::1"}
    if (
        (parsed.scheme != "https" and not local_http)
        or not parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or parsed.path != "/auth/confirm"
    ):
        raise HTTPException(status_code=503, detail="Authentication redirect is not configured.")
    return value


def _auth_config() -> tuple[str, str]:
    base_url = os.getenv("SUPABASE_URL", "").strip().rstrip("/")
    publishable_key = os.getenv("SUPABASE_PUBLISHABLE_KEY", "").strip()
    parsed = urlparse(base_url)
    try:
        parsed.port
    except ValueError as exc:
        raise HTTPException(status_code=503, detail="Authentication service is not configured.") from exc
    if (
        parsed.scheme != "https"
        or not parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or parsed.path not in ("", "/")
        or not publishable_key
    ):
        raise HTTPException(status_code=503, detail="Authentication service is not configured.")
    return base_url, publishable_key


async def _provider_request(
    request: Request,
    method: str,
    path: str,
    *,
    json_body: dict[str, str] | None = None,
    access_token: str | None = None,
) -> dict[str, Any]:
    base_url, publishable_key = _auth_config()
    headers = {"apikey": publishable_key, "Accept": "application/json"}
    if access_token:
        headers["Authorization"] = f"Bearer {access_token}"

    try:
        async with httpx.AsyncClient(
            base_url=base_url,
            timeout=httpx.Timeout(8.0, connect=3.0),
            transport=getattr(request.app.state, "supabase_auth_transport", None),
        ) as client:
            result = await client.request(method, path, json=json_body, headers=headers)
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=503, detail="Authentication service is temporarily unavailable.") from exc

    if result.status_code == 429:
        raise HTTPException(status_code=429, detail="Too many authentication attempts. Please try again later.")
    if result.status_code >= 500:
        raise HTTPException(status_code=503, detail="Authentication service is temporarily unavailable.")
    if result.status_code < 200 or result.status_code >= 300:
        raise HTTPException(status_code=401, detail="Authentication request could not be completed.")

    try:
        payload = result.json() if result.content else {}
    except ValueError as exc:
        raise HTTPException(status_code=503, detail="Authentication service returned an invalid response.") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=503, detail="Authentication service returned an invalid response.")
    return payload


def _session_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Return only documented session fields; never forward arbitrary provider data."""
    session = {
        key: payload[key]
        for key in ("access_token", "refresh_token", "expires_in", "expires_at", "token_type")
        if key in payload
    }
    if not isinstance(session.get("access_token"), str) or not isinstance(session.get("refresh_token"), str):
        raise HTTPException(status_code=503, detail="Authentication service returned an incomplete session.")
    return session


@router.post("/register", status_code=status.HTTP_202_ACCEPTED)
async def register(payload: CredentialsRequest, request: Request) -> dict[str, str]:
    """Create an account through Supabase Auth without revealing account existence."""
    email = payload.email.strip().lower()
    if not _EMAIL.fullmatch(email):
        raise HTTPException(status_code=422, detail="Enter a valid email address.")
    redirect_url = _auth_redirect_url()
    try:
        await _provider_request(
            request,
            "POST",
            f"/auth/v1/signup?{urlencode({'redirect_to': redirect_url})}",
            json_body={"email": email, "password": payload.password},
        )
    except HTTPException as exc:
        # Supabase may return a client error for an existing account. Normalize
        # provider 4xx responses to the same generic registration outcome.
        if exc.status_code != 401:
            raise
    return {"message": "If registration is available, confirmation instructions will be sent by email."}


@router.post("/login")
async def login(payload: CredentialsRequest, request: Request) -> dict[str, Any]:
    """Exchange credentials for a Supabase session; provider errors are not exposed."""
    email = payload.email.strip().lower()
    if not _EMAIL.fullmatch(email):
        raise HTTPException(status_code=422, detail="Enter a valid email address.")
    result = await _provider_request(
        request,
        "POST",
        "/auth/v1/token?grant_type=password",
        json_body={"email": email, "password": payload.password},
    )
    return {"session": _session_payload(result)}


@router.post("/refresh")
async def refresh(payload: RefreshRequest, request: Request) -> dict[str, Any]:
    """Rotate a session using its refresh token."""
    result = await _provider_request(
        request,
        "POST",
        "/auth/v1/token?grant_type=refresh_token",
        json_body={"refresh_token": payload.refresh_token},
    )
    return {"session": _session_payload(result)}


@router.post("/recover", status_code=status.HTTP_202_ACCEPTED)
async def request_password_recovery(payload: RecoveryRequest, request: Request) -> dict[str, str]:
    """Send a password reset email without revealing whether the account exists."""
    email = payload.email.strip().lower()
    if not _EMAIL.fullmatch(email):
        raise HTTPException(status_code=422, detail="Enter a valid email address.")
    redirect_url = _auth_redirect_url()
    try:
        await _provider_request(
            request,
            "POST",
            f"/auth/v1/recover?{urlencode({'redirect_to': redirect_url})}",
            json_body={"email": email},
        )
    except HTTPException as exc:
        if exc.status_code == 429 or exc.status_code == 503:
            raise
        # Normalize provider client errors so account existence is not disclosed.
    return {"message": "თუ ანგარიშის აღდგენა შესაძლებელია, ინსტრუქცია ელფოსტაზე გამოიგზავნება."}


@router.post("/verify")
async def verify_auth_email(payload: VerifyAuthRequest, request: Request) -> dict[str, Any]:
    """Exchange a one-time signup/recovery email token hash for a short-lived session."""
    result = await _provider_request(
        request,
        "POST",
        "/auth/v1/verify",
        json_body={"token_hash": payload.token_hash, "type": payload.type},
    )
    return {"session": _session_payload(result)}


@router.post("/password")
async def update_password(
    payload: PasswordUpdateRequest,
    request: Request,
    user: AuthenticatedUser = Depends(require_authenticated_user),
) -> dict[str, str]:
    """Set a new password only with a verified recovery or authenticated session."""
    await _provider_request(
        request,
        "PUT",
        "/auth/v1/user",
        json_body={"password": payload.password},
        access_token=user.access_token,
    )
    return {"message": "პაროლი წარმატებით განახლდა."}


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    request: Request,
    user: AuthenticatedUser = Depends(require_authenticated_user),
) -> Response:
    """Revoke the current provider session using the already verified bearer token."""
    await _provider_request(
        request,
        "POST",
        "/auth/v1/logout",
        access_token=user.access_token,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
