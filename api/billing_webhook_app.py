"""Isolated FastAPI process for verified Stripe webhooks."""

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from api.billing_webhook import router as stripe_webhook_router

app = FastAPI(
    title="AI Command Center Billing Webhook",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)
app.include_router(stripe_webhook_router)


@app.get("/health/live", include_in_schema=False)
async def liveness() -> dict[str, str]:
    return {"status": "alive"}


@app.get("/health/ready", include_in_schema=False)
async def readiness() -> JSONResponse:
    return JSONResponse(status_code=503, content={"status": "not_ready"})
