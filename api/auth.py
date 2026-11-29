"""Supabase Auth token verification for API requests.

The API validates user tokens against the configured Supabase Auth server.
It never decodes JWTs without signature verification and never accepts a
client-supplied user or tenant identifier as proof of identity.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from urllib.parse import urlparse

import httpx
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer


class AuthenticationError(Exception):
    """The supplied bearer token is missing, invalid, or expired."""


class AuthenticationProviderUnavailable(Exception):
    """The configured identity provider could not validate the token."""


@dataclass(frozen=True)
class AuthenticatedUser:
    id: str
    access_token: str = field(default="", repr=False)
    publishable_key: str = field(default="", repr=False)


def _provider_config() -> tuple[str, str]:
    base_url = os.getenv("SUPABASE_URL", "").strip().rstrip("/")
    publishable_key = os.getenv("SUPABASE_PUBLISHABLE_KEY", "").strip()

    parsed = urlparse(base_url)
    try:
        parsed.port
    except ValueError as exc:
        raise AuthenticationProviderUnavailable(
            "Authentication provider configuration is incomplete or invalid."
        ) from exc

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
        raise AuthenticationProviderUnavailable(
            "Authentication provider configuration is incomplete or invalid."
        )

    return base_url, publishable_key


_bearer_scheme = HTTPBearer(auto_error=False)


async def require_authenticated_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
) -> AuthenticatedUser:
    """FastAPI dependency that rejects missing/invalid identity and fails closed."""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Bearer authentication is required.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        return await verify_supabase_access_token(credentials.credentials)
    except AuthenticationError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="The access token is invalid or expired.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    except AuthenticationProviderUnavailable as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication is temporarily unavailable.",
        ) from exc


async def verify_supabase_access_token(
    token: str,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> AuthenticatedUser:
    """Validate a token with Supabase and retain it only for request-scoped RLS calls."""
    if (
        not isinstance(token, str)
        or not token
        or token != token.strip()
        or len(token) > 8192
        or any(ord(character) < 33 or ord(character) > 126 for character in token)
    ):
        raise AuthenticationError("A valid bearer token is required.")

    base_url, publishable_key = _provider_config()

    try:
        async with httpx.AsyncClient(
            base_url=base_url,
            timeout=httpx.Timeout(5.0, connect=2.0),
            transport=transport,
        ) as client:
            response = await client.get(
                "/auth/v1/user",
                headers={
                    "apikey": publishable_key,
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/json",
                },
            )
    except httpx.HTTPError as exc:
        raise AuthenticationProviderUnavailable(
            "Authentication provider is temporarily unavailable."
        ) from exc

    if response.status_code in (401, 403):
        raise AuthenticationError("The bearer token is invalid or expired.")
    if response.status_code != 200:
        raise AuthenticationProviderUnavailable(
            "Authentication provider is temporarily unavailable."
        )

    try:
        payload = response.json()
    except ValueError as exc:
        raise AuthenticationProviderUnavailable(
            "Authentication provider returned an invalid response."
        ) from exc

    user_id = payload.get("id") if isinstance(payload, dict) else None
    if not isinstance(user_id, str) or not user_id.strip():
        raise AuthenticationProviderUnavailable(
            "Authentication provider returned an invalid user identity."
        )

    return AuthenticatedUser(
        id=user_id,
        access_token=token,
        publishable_key=publishable_key,
    )
