"""Minimal, deliberately fail-closed HTTP entry point.

Only liveness/readiness probes are exposed until authentication, tenant
isolation, persistence, and authorization are implemented.
"""

from fastapi import FastAPI
from fastapi.responses import JSONResponse

app = FastAPI(
    title="AI Command Center API",
    version="0.1.0",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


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
                "authentication": "not_implemented",
                "tenant_isolation": "not_implemented",
                "database": "not_implemented",
                "task_queue": "not_implemented",
            },
        },
    )
