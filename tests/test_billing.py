import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from api.app import app
from api.auth import AuthenticatedUser, require_authenticated_user


ORG_ID = "11111111-1111-4111-8111-111111111111"


class BillingApiTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        self.environment = patch.dict(
            os.environ,
            {
                "SUPABASE_URL": "https://example-project.supabase.co",
                "STRIPE_SECRET_KEY": "sk_test_example",
                "BILLING_WEBHOOK_ENABLED": "true",
                "STRIPE_PRICE_STARTER": "price_starter_test",
                "STRIPE_PRICE_PRO": "price_pro_test",
                "STRIPE_PRICE_BUSINESS": "price_business_test",
                "BILLING_SUCCESS_URL": "https://app.example.com/billing/success",
                "BILLING_CANCEL_URL": "https://app.example.com/billing/cancel",
            },
        )
        self.environment.start()

        async def verified_user():
            return AuthenticatedUser(
                id="verified-user",
                access_token="verified-access-token",
                publishable_key="sb_publishable_test",
            )

        app.dependency_overrides[require_authenticated_user] = verified_user

    def tearDown(self):
        app.dependency_overrides.pop(require_authenticated_user, None)
        app.state.supabase_transport = None
        self.environment.stop()

    def _transport(
        self, *, role="owner", sales_enabled=True, customer_id=None,
        current_plan="free", current_status="active",
    ):
        def handler(request):
            if request.url.path == "/rest/v1/organization_memberships":
                return httpx.Response(200, json=[{"role": role, "status": "active"}])
            if request.url.path == "/rest/v1/ai_subscription_plans":
                if request.url.params.get("plan_code") == "eq.starter":
                    return httpx.Response(200, json=[{
                        "plan_code": "starter",
                        "sales_enabled": sales_enabled,
                        "monthly_price_usd": "19.00",
                    }])
                return httpx.Response(200, json=[{
                    "plan_code": "free",
                    "display_name": "Free",
                    "monthly_price_usd": "0.00",
                    "monthly_task_limit": 10,
                    "concurrent_task_limit": 1,
                    "sales_enabled": True,
                }])
            if request.url.path == "/rest/v1/organization_subscriptions":
                return httpx.Response(200, json=[{
                    "plan_code": current_plan,
                    "status": current_status,
                    "billing_customer_id": customer_id,
                }])
            raise AssertionError(f"Unexpected Supabase path: {request.url.path}")

        app.state.supabase_transport = httpx.MockTransport(handler)

    def test_owner_can_create_idempotent_checkout_session(self):
        self._transport()
        session = SimpleNamespace(
            id="cs_test_123",
            url="https://checkout.stripe.com/c/pay_test_123",
        )
        stripe_price = SimpleNamespace(
            active=True,
            currency="usd",
            unit_amount=1900,
            recurring=SimpleNamespace(interval="month", interval_count=1),
        )
        with patch("api.billing.stripe.Price.retrieve", return_value=stripe_price) as retrieve_price, \
             patch("api.billing.stripe.checkout.Session.create", return_value=session) as create:
            response = self.client.post(
                f"/v1/organizations/{ORG_ID}/billing/checkout",
                headers={"Idempotency-Key": "checkout-idempotency-0001"},
                json={"plan_code": "starter"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["session_id"], "cs_test_123")
        self.assertEqual(response.json()["checkout_url"], session.url)
        kwargs = create.call_args.kwargs
        self.assertEqual(kwargs["mode"], "subscription")
        self.assertEqual(kwargs["line_items"], [{"price": "price_starter_test", "quantity": 1}])
        self.assertEqual(kwargs["metadata"]["organization_id"], ORG_ID)
        self.assertEqual(kwargs["subscription_data"]["metadata"]["plan_code"], "starter")
        self.assertEqual(
            kwargs["idempotency_key"],
            f"org:{ORG_ID}:starter:checkout-idempotency-0001",
        )
        self.assertEqual(kwargs["api_key"], "sk_test_example")
        retrieve_price.assert_called_once_with("price_starter_test", api_key="sk_test_example")

    def test_checkout_rejects_stripe_price_that_differs_from_plan_catalog(self):
        self._transport()
        mismatched_price = SimpleNamespace(
            active=True,
            currency="usd",
            unit_amount=1901,
            recurring=SimpleNamespace(interval="month", interval_count=1),
        )
        with patch("api.billing.stripe.Price.retrieve", return_value=mismatched_price), \
             patch("api.billing.stripe.checkout.Session.create") as create:
            response = self.client.post(
                f"/v1/organizations/{ORG_ID}/billing/checkout",
                headers={"Idempotency-Key": "checkout-idempotency-0006"},
                json={"plan_code": "starter"},
            )
        self.assertEqual(response.status_code, 503)
        self.assertIn("does not match", response.json()["detail"])
        create.assert_not_called()

    def test_non_owner_cannot_create_checkout(self):
        self._transport(role="admin")
        with patch("api.billing.stripe.checkout.Session.create") as create:
            response = self.client.post(
                f"/v1/organizations/{ORG_ID}/billing/checkout",
                headers={"Idempotency-Key": "checkout-idempotency-0002"},
                json={"plan_code": "starter"},
            )
        self.assertEqual(response.status_code, 403)
        create.assert_not_called()

    def test_existing_past_due_paid_subscription_cannot_create_duplicate_checkout(self):
        self._transport(current_plan="starter", current_status="past_due", customer_id="cus_test_customer123")
        with patch("api.billing.stripe.checkout.Session.create") as create:
            response = self.client.post(
                f"/v1/organizations/{ORG_ID}/billing/checkout",
                headers={"Idempotency-Key": "checkout-idempotency-0005"},
                json={"plan_code": "pro"},
            )
        self.assertEqual(response.status_code, 409)
        self.assertIn("billing portal", response.json()["detail"])
        create.assert_not_called()

    def test_plan_must_be_enabled_for_purchase(self):
        self._transport(sales_enabled=False)
        with patch("api.billing.stripe.checkout.Session.create") as create:
            response = self.client.post(
                f"/v1/organizations/{ORG_ID}/billing/checkout",
                headers={"Idempotency-Key": "checkout-idempotency-0003"},
                json={"plan_code": "starter"},
            )
        self.assertEqual(response.status_code, 409)
        create.assert_not_called()

    def test_paid_plan_catalog_is_visible_with_purchase_state(self):
        self._transport()
        response = self.client.get("/v1/billing/plans")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["plans"][0]["plan_code"], "free")

    def test_billing_portal_requires_existing_stripe_customer(self):
        self._transport(customer_id="cus_test_customer123")
        portal = SimpleNamespace(url="https://billing.stripe.com/p/session_test")
        with patch("api.billing.stripe.billing_portal.Session.create", return_value=portal) as create:
            response = self.client.post(f"/v1/organizations/{ORG_ID}/billing/portal")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["portal_url"], portal.url)
        self.assertEqual(create.call_args.kwargs["customer"], "cus_test_customer123")

    def test_invalid_checkout_idempotency_key_is_rejected(self):
        self._transport()
        with patch("api.billing.stripe.checkout.Session.create") as create:
            response = self.client.post(
                f"/v1/organizations/{ORG_ID}/billing/checkout",
                headers={"Idempotency-Key": "contains spaces and punctuation!"},
                json={"plan_code": "starter"},
            )
        self.assertEqual(response.status_code, 422)
        create.assert_not_called()

    def test_checkout_fails_closed_until_webhook_activation_is_enabled(self):
        self._transport()
        with patch.dict(os.environ, {"BILLING_WEBHOOK_ENABLED": "false"}), \
             patch("api.billing.stripe.checkout.Session.create") as create:
            response = self.client.post(
                f"/v1/organizations/{ORG_ID}/billing/checkout",
                headers={"Idempotency-Key": "checkout-idempotency-0007"},
                json={"plan_code": "starter"},
            )
        self.assertEqual(response.status_code, 503)
        self.assertIn("webhooks", response.json()["detail"])
        create.assert_not_called()

    def test_missing_stripe_configuration_fails_closed(self):
        self._transport()
        with patch.dict(os.environ, {"STRIPE_SECRET_KEY": ""}):
            response = self.client.post(
                f"/v1/organizations/{ORG_ID}/billing/checkout",
                headers={"Idempotency-Key": "checkout-idempotency-0004"},
                json={"plan_code": "starter"},
            )
        self.assertEqual(response.status_code, 503)


if __name__ == "__main__":
    unittest.main()
