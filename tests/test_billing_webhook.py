import hashlib
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from api.billing_webhook_app import app


ORG_ID = "11111111-1111-4111-8111-111111111111"
RAW_PAYLOAD = b'{"id":"evt_123456789012345678901234","type":"customer.subscription.updated"}'


def _subscription(status="active"):
    return SimpleNamespace(
        id="sub_123456789012345678901234",
        customer="cus_123456789012345678901234",
        metadata={"organization_id": ORG_ID, "plan_code": "not_trusted"},
        status=status,
        current_period_start=1795910400,
        current_period_end=1798502400,
        items=SimpleNamespace(
            data=[
                SimpleNamespace(
                    price=SimpleNamespace(id="price_starter_test")
                )
            ]
        ),
    )


class StripeWebhookTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        self.environment = patch.dict(
            os.environ,
            {
                "SUPABASE_URL": "https://example-project.supabase.co",
                "SUPABASE_SERVICE_ROLE_KEY": "service_role_server_only",
                "STRIPE_SECRET_KEY": "sk_test_example",
                "STRIPE_WEBHOOK_SECRET": "whsec_test_example",
                "STRIPE_PRICE_STARTER": "price_starter_test",
                "STRIPE_PRICE_PRO": "price_pro_test",
                "STRIPE_PRICE_BUSINESS": "price_business_test",
            },
        )
        self.environment.start()

    def tearDown(self):
        self.environment.stop()

    @patch("api.billing_webhook._service_supabase_rpc", new_callable=AsyncMock)
    @patch("api.billing_webhook._retrieve_subscription", new_callable=AsyncMock)
    @patch("api.billing_webhook.stripe.Webhook.construct_event")
    def test_valid_subscription_event_is_verified_and_synced(self, construct_event, retrieve, rpc):
        construct_event.return_value = SimpleNamespace(
            id="evt_123456789012345678901234",
            type="customer.subscription.updated",
            created=1795910400,
            data=SimpleNamespace(object=SimpleNamespace(id="sub_123456789012345678901234")),
        )
        retrieve.return_value = _subscription("active")
        rpc.return_value = "applied"

        response = self.client.post(
            "/v1/billing/stripe/webhook",
            content=RAW_PAYLOAD,
            headers={"stripe-signature": "t=123,v1=valid"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["result"], "applied")
        construct_event.assert_called_once_with(
            RAW_PAYLOAD,
            "t=123,v1=valid",
            "whsec_test_example",
        )
        args = rpc.await_args.args
        self.assertEqual(args[0], "apply_stripe_subscription_event")
        payload = args[1]
        self.assertEqual(payload["p_organization_id"], ORG_ID)
        self.assertEqual(payload["p_plan_code"], "starter")
        self.assertEqual(payload["p_status"], "active")
        self.assertEqual(payload["p_event_created_at"], "2026-11-29T00:00:00+00:00")
        retrieve.assert_awaited_once_with("sub_123456789012345678901234", "sk_test_example")
        self.assertEqual(payload["p_customer_id"], "cus_123456789012345678901234")
        self.assertEqual(payload["p_subscription_id"], "sub_123456789012345678901234")
        self.assertEqual(payload["p_payload_sha256"], hashlib.sha256(RAW_PAYLOAD).hexdigest())

    @patch("api.billing_webhook.stripe.Webhook.construct_event", side_effect=ValueError("bad signature"))
    def test_invalid_signature_is_rejected(self, construct_event):
        response = self.client.post(
            "/v1/billing/stripe/webhook",
            content=RAW_PAYLOAD,
            headers={"stripe-signature": "invalid"},
        )
        self.assertEqual(response.status_code, 400)

    @patch("api.billing_webhook._service_supabase_rpc", new_callable=AsyncMock)
    @patch("api.billing_webhook._retrieve_subscription", new_callable=AsyncMock)
    @patch("api.billing_webhook.stripe.Webhook.construct_event")
    def test_duplicate_stripe_event_is_acknowledged(self, construct_event, retrieve, rpc):
        construct_event.return_value = SimpleNamespace(
            id="evt_123456789012345678901234",
            type="customer.subscription.updated",
            created=1795910400,
            data=SimpleNamespace(object=SimpleNamespace(id="sub_123456789012345678901234")),
        )
        retrieve.return_value = _subscription("active")
        rpc.return_value = "duplicate"
        response = self.client.post(
            "/v1/billing/stripe/webhook",
            content=RAW_PAYLOAD,
            headers={"stripe-signature": "valid"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["result"], "duplicate")

    @patch("api.billing_webhook._service_supabase_rpc", new_callable=AsyncMock)
    @patch("api.billing_webhook.stripe.Webhook.construct_event")
    def test_unknown_event_is_ignored_without_database_write(self, construct_event, rpc):
        construct_event.return_value = SimpleNamespace(
            id="evt_123456789012345678901234",
            type="customer.updated",
            data=SimpleNamespace(object={}),
        )
        response = self.client.post(
            "/v1/billing/stripe/webhook",
            content=RAW_PAYLOAD,
            headers={"stripe-signature": "valid"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["ignored"])
        rpc.assert_not_awaited()

    @patch("api.billing_webhook._service_supabase_rpc", new_callable=AsyncMock)
    @patch("api.billing_webhook._retrieve_subscription", new_callable=AsyncMock)
    @patch("api.billing_webhook.stripe.Webhook.construct_event")
    def test_failed_invoice_marks_subscription_past_due(self, construct_event, retrieve, rpc):
        construct_event.return_value = SimpleNamespace(
            id="evt_223456789012345678901234",
            type="invoice.payment_failed",
            created=1795910400,
            data=SimpleNamespace(object={"subscription": "sub_123456789012345678901234"}),
        )
        retrieve.return_value = _subscription("active")
        rpc.return_value = "applied"
        response = self.client.post(
            "/v1/billing/stripe/webhook",
            content=RAW_PAYLOAD,
            headers={"stripe-signature": "valid"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(rpc.await_args.args[1]["p_status"], "past_due")
        retrieve.assert_awaited_once_with(
            "sub_123456789012345678901234",
            "sk_test_example",
        )

    @patch("api.billing_webhook._service_supabase_rpc", new_callable=AsyncMock)
    @patch("api.billing_webhook._retrieve_subscription", new_callable=AsyncMock)
    @patch("api.billing_webhook.stripe.Webhook.construct_event")
    def test_unmapped_price_fails_closed(self, construct_event, retrieve, rpc):
        subscription = _subscription("active")
        subscription.items = SimpleNamespace(
            data=[SimpleNamespace(price=SimpleNamespace(id="price_unmapped"))]
        )
        construct_event.return_value = SimpleNamespace(
            id="evt_123456789012345678901234",
            type="customer.subscription.updated",
            created=1795910400,
            data=SimpleNamespace(object=SimpleNamespace(id="sub_123456789012345678901234")),
        )
        retrieve.return_value = subscription
        response = self.client.post(
            "/v1/billing/stripe/webhook",
            content=RAW_PAYLOAD,
            headers={"stripe-signature": "valid"},
        )
        self.assertEqual(response.status_code, 503)
        rpc.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
