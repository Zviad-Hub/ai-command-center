"""Minimal, deliberately fail-closed HTTP entry point."""

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pathlib import Path
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import Response

from api.auth import AuthenticatedUser, require_authenticated_user
from api.auth_routes import router as auth_router
from api.billing import router as billing_router
from api.organizations import router as organizations_router
from api.preferences import router as preferences_router
from api.tasks import router as tasks_router


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Apply conservative defaults to every API response."""

    async def dispatch(self, request: Request, call_next) -> Response:
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; object-src 'none'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
        response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
        return response


app = FastAPI(
    title="AI Command Center API",
    version="0.3.0",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


@app.exception_handler(RequestValidationError)
async def sanitized_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    """Never echo passwords, refresh tokens, or arbitrary submitted values in 422 bodies."""
    safe_errors = [
        {
            "loc": list(error.get("loc", ())),
            "msg": error.get("msg", "Invalid request."),
            "type": error.get("type", "value_error"),
        }
        for error in exc.errors()
    ]
    return JSONResponse(status_code=422, content={"detail": safe_errors})


app.add_middleware(SecurityHeadersMiddleware)
app.include_router(auth_router)
app.include_router(billing_router)
app.include_router(organizations_router)
app.include_router(preferences_router)
app.include_router(tasks_router)

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")


@app.get("/", include_in_schema=False)
async def customer_dashboard() -> FileResponse:
    """Serve the same-origin customer dashboard without external scripts or CDNs."""
    return FileResponse(WEB_DIR / "index.html", media_type="text/html")


@app.get("/auth/confirm", include_in_schema=False)
async def auth_email_confirmation() -> FileResponse:
    """Serve the same-origin dashboard for Supabase signup/recovery token exchange."""
    return FileResponse(WEB_DIR / "index.html", media_type="text/html")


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
                "task_queue": "durable_queue_added_worker_requires_production_deployment",
            },
        },
    )
