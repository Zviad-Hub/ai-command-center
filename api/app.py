"""Minimal, deliberately fail-closed HTTP entry point."""

from fastapi import Depends, FastAPI
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

from api.auth import AuthenticatedUser, require_authenticated_user
from api.auth_routes import router as auth_router
from api.organizations import router as organizations_router


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Apply conservative defaults to every API response."""

    async def dispatch(self, request: Request, call_next) -> Response:
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'; base-uri 'none'"
        response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
        return response


app = FastAPI(
    title="AI Command Center API",
    version="0.3.0",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)

app.add_middleware(SecurityHeadersMiddleware)
app.include_router(auth_router)
app.include_router(organizations_router)


@app.get("/v1/me")
async def current_user(user: AuthenticatedUser = Depends(require_authenticated_user)) -> dict[str, str]:
    """Return only the authenticated caller's canonical identity."""
    return {"user_id": user.id}


@app.get("/health/live", include_in_schema=False)
async def liveness() -> dict[str, str]:
    """Confirm that the process is running; this is not a readiness signal."""
    return {"status": "alive"}


@app.get("/health/ready", include_in_schema=False)
async def readiness() -> JSONResponse:
    """Fail closed until production dependencies and security gates exist."""
    return JSONResponse(
        status_code=503,
        content={
            "status": "not_ready",
            "checks": {
                "authentication": "integration_added_not_production_configured",
                "tenant_isolation": "database_rls_migration_added_not_production_verified",
                "database": "not_implemented",
                "task_queue": "not_implemented",
            },
        },
    )
