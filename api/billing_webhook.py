"""Stripe webhook receiver isolated from the customer API process."""

from __future__ import annotations

import asyncio
import hashlib
import os
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse
from uuid import UUID

import httpx
import stripe
from fastapi import APIRouter, HTTPException, Request

router = APIRouter(prefix="/v1/billing", tags=["billing"])


def _get(value: Any, key: str, default: Any = None) -> Any:
    if isinstance(value, dict):
        return value.get(key, default)
    return getattr(value, key, default)


def _iso_timestamp(value: Any) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise HTTPException(status_code=503, detail="Stripe subscription period is invalid.")
    try:
        return datetime.fromtimestamp(value, tz=timezone.utc).isoformat()
    except (OverflowError, OSError, ValueError) as exc:
        raise HTTPException(status_code=503, detail="Stripe subscription period is invalid.") from exc


def _plan_code_for_price(price_id: str) -> str | None:
    for plan_code, env_name in (
        ("starter", "STRIPE_PRICE_STARTER"),
        ("pro", "STRIPE_PRICE_PRO"),
        ("business", "STRIPE_PRICE_BUSINESS"),
    ):
        configured = os.getenv(env_name, "").strip()
        if configured and configured == price_id:
            return plan_code
    return None


def _subscription_price_id(subscription: Any) -> str | None:
    items = _get(_get(subscription, "items", {}), "data", [])
    if not isinstance(items, (list, tuple)):
        return None
    for item in items:
        price = _get(item, "price", {})
        price_id = _get(price, "id")
        if isinstance(price_id, str) and price_id.startswith("price_"):
            mapped = _plan_code_for_price(price_id)
            if mapped:
                return price_id
    return None


async def _service_supabase_rpc(name: str, arguments: dict[str, Any]) -> Any:
    base_url = os.getenv("SUPABASE_URL", "").strip().rstrip("/")
    service_key = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    parsed = urlparse(base_url)
    if parsed.scheme != "https" or not parsed.netloc or not service_key:
        raise HTTPException(status_code=503, detail="Billing synchronization is not configured.")
    try:
        async with httpx.AsyncClient(
            base_url=base_url,
            timeout=httpx.Timeout(10.0, connect=3.0),
        ) as client:
            response = await client.post(
                f"/rest/v1/rpc/{name}",
                headers={
                    "apikey": service_key,
                    "Authorization": f"Bearer {service_key}",
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
                json=arguments,
            )
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=503, detail="Subscription database is temporarily unavailable.") from exc
    if response.status_code not in (200, 201):
        raise HTTPException(status_code=503, detail="Subscription database could not apply the billing event.")
    try:
        return response.json()
    except ValueError as exc:
        raise HTTPException(status_code=503, detail="Subscription database returned an invalid response.") from exc


async def _retrieve_subscription(subscription_id: str, secret_key: str) -> Any:
    try:
        return await asyncio.to_thread(
            stripe.Subscription.retrieve,
            subscription_id,
            api_key=secret_key,
        )
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Stripe subscription details are temporarily unavailable.") from exc


@router.post("/stripe/webhook")
async def receive_stripe_webhook(request: Request) -> dict[str, Any]:
    """Verify Stripe signatures, map configured prices, and sync subscriptions idempotently."""
    secret_key = os.getenv("STRIPE_SECRET_KEY", "").strip()
    webhook_secret = os.getenv("STRIPE_WEBHOOK_SECRET", "").strip()
    signature = request.headers.get("stripe-signature", "")
    if (
        not secret_key.startswith(("sk_test_", "sk_live_"))
        or not webhook_secret.startswith("whsec_")
        or not signature
    ):
        raise HTTPException(status_code=503, detail="Stripe webhook is not configured.")

    payload = await request.body()
    if not payload or len(payload) > 2_000_000:
        raise HTTPException(status_code=413, detail="Stripe webhook payload is invalid.")

    try:
        event = stripe.Webhook.construct_event(payload, signature, webhook_secret)
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Stripe webhook signature is invalid.") from exc

    event_id = _get(event, "id")
    event_type = _get(event, "type")
    data = _get(event, "data", {})
    event_object = _get(data, "object", {})
    if not isinstance(event_id, str) or not isinstance(event_type, str):
        raise HTTPException(status_code=400, detail="Stripe webhook event is invalid.")

    supported_types = {
        "checkout.session.completed",
        "customer.subscription.created",
        "customer.subscription.updated",
        "customer.subscription.deleted",
        "invoice.paid",
        "invoice.payment_failed",
    }
    if event_type not in supported_types:
        return {"received": True, "ignored": True}

    if event_type.startswith("customer.subscription."):
        subscription_id = _get(event_object, "id")
    else:
        if event_type == "checkout.session.completed" and _get(event_object, "mode") != "subscription":
            return {"received": True, "ignored": True}
        subscription_id = _get(event_object, "subscription")
        if subscription_id is None:
            parent = _get(event_object, "parent", {})
            subscription_details = _get(parent, "subscription_details", {})
            subscription_id = _get(subscription_details, "subscription")
        if isinstance(subscription_id, dict):
            subscription_id = _get(subscription_id, "id")
    if not isinstance(subscription_id, str) or not subscription_id.startswith("sub_"):
        return {"received": True, "ignored": True}

    # Retrieve the current subscription state, not a potentially stale event snapshot.
    subscription = await _retrieve_subscription(subscription_id, secret_key)

    metadata = _get(subscription, "metadata", {})
    organization_id = _get(metadata, "organization_id")
    try:
        organization_id = str(UUID(str(organization_id)))
    except (ValueError, TypeError, AttributeError) as exc:
        raise HTTPException(status_code=400, detail="Stripe subscription is missing organization metadata.") from exc

    price_id = _subscription_price_id(subscription)
    plan_code = _plan_code_for_price(price_id or "")
    if plan_code is None:
        raise HTTPException(status_code=503, detail="Stripe subscription price is not mapped to an active plan.")

    raw_status = _get(subscription, "status")
    status_map = {
        "active": "active",
        "trialing": "trialing",
        "past_due": "past_due",
        "unpaid": "past_due",
        "incomplete": "past_due",
        "paused": "past_due",
        "canceled": "canceled",
        "incomplete_expired": "canceled",
    }
    subscription_status = status_map.get(str(raw_status))
    if event_type == "invoice.payment_failed" and subscription_status != "canceled":
        subscription_status = "past_due"
    if subscription_status is None:
        raise HTTPException(status_code=503, detail="Stripe subscription status is not supported.")

    subscription_id = _get(subscription, "id")
    customer_id = _get(subscription, "customer")
    if isinstance(customer_id, dict):
        customer_id = _get(customer_id, "id")
    if not isinstance(subscription_id, str) or not isinstance(customer_id, str):
        raise HTTPException(status_code=503, detail="Stripe subscription identity is invalid.")

    event_created_at = _iso_timestamp(_get(event, "created"))
    period_start = _iso_timestamp(_get(subscription, "current_period_start"))
    period_end = _iso_timestamp(_get(subscription, "current_period_end"))
    payload_hash = hashlib.sha256(payload).hexdigest()
    result = await _service_supabase_rpc(
        "apply_stripe_subscription_event",
        {
            "p_event_id": event_id,
            "p_event_type": event_type,
            "p_event_created_at": event_created_at,
            "p_payload_sha256": payload_hash,
            "p_organization_id": organization_id,
            "p_plan_code": plan_code,
            "p_status": subscription_status,
            "p_customer_id": customer_id,
            "p_subscription_id": subscription_id,
            "p_period_start": period_start,
            "p_period_end": period_end,
        },
    )
    if result not in {"applied", "duplicate", "stale"}:
        raise HTTPException(status_code=503, detail="Stripe subscription event was not applied.")
    return {"received": True, "result": result}
