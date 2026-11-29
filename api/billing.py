"""Authenticated Stripe checkout and customer billing portal endpoints."""

from __future__ import annotations

import asyncio
import os
import re
from decimal import Decimal, InvalidOperation
from typing import Any, Literal
from urllib.parse import urlparse
from uuid import UUID

import stripe
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, ConfigDict

from api.auth import AuthenticatedUser, require_authenticated_user
from api.organizations import _request_supabase

router = APIRouter(tags=["billing"])


class CheckoutRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    plan_code: Literal["starter", "pro", "business"]


def _stripe_config() -> tuple[str, str, str]:
    secret_key = os.getenv("STRIPE_SECRET_KEY", "").strip()
    success_url = os.getenv("BILLING_SUCCESS_URL", "").strip()
    cancel_url = os.getenv("BILLING_CANCEL_URL", "").strip()
    if os.getenv("BILLING_WEBHOOK_ENABLED", "false").strip().lower() not in {"1", "true", "yes"}:
        raise HTTPException(status_code=503, detail="Verified Stripe webhooks are not enabled.")
    if not secret_key or not secret_key.startswith(("sk_test_", "sk_live_")):
        raise HTTPException(status_code=503, detail="Billing is not configured.")
    for value in (success_url, cancel_url):
        parsed = urlparse(value)
        if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password:
            raise HTTPException(status_code=503, detail="Billing return URLs are not configured securely.")
    return secret_key, success_url, cancel_url


async def _verify_stripe_price(price_id: str, plan_price: Any, secret_key: str) -> None:
    """Fail closed unless Stripe's active recurring price matches the public plan catalog."""
    try:
        expected_amount = Decimal(str(plan_price)) * 100
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise HTTPException(status_code=503, detail="Subscription plan price is invalid.") from exc
    if expected_amount != expected_amount.to_integral_value():
        raise HTTPException(status_code=503, detail="Subscription plan price must use whole cents.")
    try:
        price = await asyncio.to_thread(
            stripe.Price.retrieve,
            price_id,
            api_key=secret_key,
        )
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Stripe price details are temporarily unavailable.") from exc
    recurring = getattr(price, "recurring", None)
    if (
        getattr(price, "active", False) is not True
        or str(getattr(price, "currency", "")).lower() != "usd"
        or getattr(price, "unit_amount", None) != int(expected_amount)
        or getattr(recurring, "interval", None) != "month"
        or getattr(recurring, "interval_count", None) != 1
    ):
        raise HTTPException(
            status_code=503,
            detail="Stripe price does not match the configured monthly plan amount.",
        )


def _price_id_for_plan(plan_code: str) -> str:
    env_name = {
        "starter": "STRIPE_PRICE_STARTER",
        "pro": "STRIPE_PRICE_PRO",
        "business": "STRIPE_PRICE_BUSINESS",
    }.get(plan_code)
    price_id = os.getenv(env_name or "", "").strip()
    if not price_id.startswith("price_"):
        raise HTTPException(status_code=503, detail="The selected plan is not connected to a Stripe price.")
    return price_id


async def _require_organization_owner(
    request: Request,
    user: AuthenticatedUser,
    organization_id: UUID,
) -> dict[str, Any]:
    memberships = await _request_supabase(
        request,
        user,
        "GET",
        "/rest/v1/organization_memberships",
        params={
            "select": "role,status",
            "organization_id": f"eq.{organization_id}",
            "user_id": f"eq.{user.id}",
            "status": "eq.active",
            "limit": "1",
        },
    )
    if not isinstance(memberships, list) or any(not isinstance(row, dict) for row in memberships):
        raise HTTPException(status_code=503, detail="Organization access could not be verified.")
    if not memberships or memberships[0].get("role") != "owner":
        raise HTTPException(status_code=403, detail="Only the organization owner can manage billing.")
    return memberships[0]


@router.get("/v1/billing/plans")
async def list_billing_plans(
    request: Request,
    user: AuthenticatedUser = Depends(require_authenticated_user),
) -> dict[str, Any]:
    """Return the public plan catalog and clearly indicate which plans are purchasable."""
    rows = await _request_supabase(
        request,
        user,
        "GET",
        "/rest/v1/ai_subscription_plans",
        params={
            "select": "plan_code,display_name,monthly_price_usd,monthly_task_limit,concurrent_task_limit,sales_enabled",
            "is_public": "eq.true",
            "order": "monthly_price_usd.asc",
        },
    )
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise HTTPException(status_code=503, detail="Billing plan catalog returned an invalid response.")
    webhook_enabled = os.getenv("BILLING_WEBHOOK_ENABLED", "false").strip().lower() in {"1", "true", "yes"}
    for row in rows:
        row["sales_enabled"] = row.get("sales_enabled") is True and webhook_enabled
    return {"plans": rows}


@router.post("/v1/organizations/{organization_id}/billing/checkout")
async def create_checkout_session(
    organization_id: UUID,
    payload: CheckoutRequest,
    request: Request,
    idempotency_key: str = Header(alias="Idempotency-Key", min_length=16, max_length=128),
    user: AuthenticatedUser = Depends(require_authenticated_user),
) -> dict[str, str]:
    """Create a Stripe subscription Checkout Session for an organization owner."""
    await _require_organization_owner(request, user, organization_id)
    if not re.fullmatch(r"[A-Za-z0-9._:-]{16,128}", idempotency_key):
        raise HTTPException(status_code=422, detail="A valid idempotency key is required.")
    secret_key, success_url, cancel_url = _stripe_config()
    plans = await _request_supabase(
        request,
        user,
        "GET",
        "/rest/v1/ai_subscription_plans",
        params={
            "select": "plan_code,sales_enabled,monthly_price_usd",
            "plan_code": f"eq.{payload.plan_code}",
            "is_public": "eq.true",
            "limit": "1",
        },
    )
    if (
        not isinstance(plans, list)
        or len(plans) != 1
        or not isinstance(plans[0], dict)
    ):
        raise HTTPException(status_code=404, detail="The selected subscription plan was not found.")
    if plans[0].get("sales_enabled") is not True:
        raise HTTPException(status_code=409, detail="This plan is not available for purchase yet.")

    price_id = _price_id_for_plan(payload.plan_code)
    await _verify_stripe_price(price_id, plans[0].get("monthly_price_usd"), secret_key)

    subscriptions = await _request_supabase(
        request,
        user,
        "GET",
        "/rest/v1/organization_subscriptions",
        params={
            "select": "plan_code,status,billing_customer_id",
            "organization_id": f"eq.{organization_id}",
            "limit": "1",
        },
    )
    if (
        not isinstance(subscriptions, list)
        or len(subscriptions) != 1
        or not isinstance(subscriptions[0], dict)
    ):
        raise HTTPException(status_code=404, detail="Organization subscription was not found.")
    current = subscriptions[0]
    if current.get("status") in {"active", "trialing", "past_due"} and current.get("plan_code") != "free":
        raise HTTPException(
            status_code=409,
            detail="The organization already has a paid subscription. Manage it in the billing portal.",
        )

    metadata = {
        "organization_id": str(organization_id),
        "plan_code": payload.plan_code,
    }
    arguments: dict[str, Any] = {
        "mode": "subscription",
        "line_items": [{"price": price_id, "quantity": 1}],
        "success_url": success_url,
        "cancel_url": cancel_url,
        "client_reference_id": str(organization_id),
        "metadata": metadata,
        "subscription_data": {"metadata": metadata},
        "billing_address_collection": "auto",
        "idempotency_key": f"org:{organization_id}:{payload.plan_code}:{idempotency_key}",
        "api_key": secret_key,
    }
    customer_id = current.get("billing_customer_id")
    if isinstance(customer_id, str) and customer_id.startswith("cus_"):
        arguments["customer"] = customer_id

    try:
        session = await asyncio.to_thread(stripe.checkout.Session.create, **arguments)
    except Exception as exc:
        raise HTTPException(status_code=502, detail="Stripe could not create a checkout session.") from exc

    checkout_url = getattr(session, "url", None)
    session_id = getattr(session, "id", None)
    if (
        not isinstance(checkout_url, str)
        or urlparse(checkout_url).scheme != "https"
        or not isinstance(session_id, str)
    ):
        raise HTTPException(status_code=502, detail="Stripe returned an invalid checkout session.")
    return {"checkout_url": checkout_url, "session_id": session_id}


@router.post("/v1/organizations/{organization_id}/billing/portal")
async def create_billing_portal_session(
    organization_id: UUID,
    request: Request,
    user: AuthenticatedUser = Depends(require_authenticated_user),
) -> dict[str, str]:
    """Create a Stripe customer portal session for the organization owner."""
    await _require_organization_owner(request, user, organization_id)
    secret_key, success_url, _ = _stripe_config()
    subscriptions = await _request_supabase(
        request,
        user,
        "GET",
        "/rest/v1/organization_subscriptions",
        params={
            "select": "billing_customer_id",
            "organization_id": f"eq.{organization_id}",
            "limit": "1",
        },
    )
    if not isinstance(subscriptions, list) or len(subscriptions) != 1:
        raise HTTPException(status_code=404, detail="Organization subscription was not found.")
    customer_id = subscriptions[0].get("billing_customer_id")
    if not isinstance(customer_id, str) or not customer_id.startswith("cus_"):
        raise HTTPException(status_code=409, detail="The organization has no Stripe customer yet.")
    try:
        session = await asyncio.to_thread(
            stripe.billing_portal.Session.create,
            customer=customer_id,
            return_url=success_url,
            api_key=secret_key,
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail="Stripe could not create a billing portal session.") from exc
    portal_url = getattr(session, "url", None)
    if not isinstance(portal_url, str) or urlparse(portal_url).scheme != "https":
        raise HTTPException(status_code=502, detail="Stripe returned an invalid billing portal session.")
    return {"portal_url": portal_url}
