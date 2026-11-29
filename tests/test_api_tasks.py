import os
import unittest
from unittest.mock import patch
from uuid import UUID

import httpx
from fastapi.testclient import TestClient

from api.app import app
from api.auth import AuthenticatedUser, require_authenticated_user


ORG_ID = "11111111-1111-4111-8111-111111111111"
TASK_ID = "22222222-2222-4222-8222-222222222222"


class TaskIntakeApiTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app, headers={"Idempotency-Key": "test-key-00000001"})
        self.env = patch.dict(
            os.environ,
            {"SUPABASE_URL": "https://example.supabase.co"},
            clear=False,
        )
        self.env.start()

        async def verified_user():
            return AuthenticatedUser(
                id="verified-user",
                access_token="verified-access-token",
                publishable_key="sb_publishable_test",
            )

        app.dependency_overrides[require_authenticated_user] = verified_user

    def tearDown(self):
        app.dependency_overrides.pop(require_authenticated_user, None)
        if hasattr(app.state, "supabase_tasks_transport"):
            del app.state.supabase_tasks_transport
        self.env.stop()

    def test_create_task_uses_verified_bearer_and_rls_scoped_postgrest(self):
        seen = {}

        def handler(request):
            seen["method"] = request.method
            seen["path"] = request.url.path
            seen["query"] = request.url.query.decode()
            seen["authorization"] = request.headers.get("authorization")
            seen["apikey"] = request.headers.get("apikey")
            seen["body"] = request.read().decode()
            return httpx.Response(
                201,
                json=[{
                    "id": TASK_ID,
                    "organization_id": ORG_ID,
                    "title": "Prepare quarterly analysis",
                    "requested_departments": ["finance", "business"],
                    "status": "submitted",
                    "created_at": "2026-11-29T00:00:00+00:00",
                    "replayed": False,
                }],
            )

        app.state.supabase_tasks_transport = httpx.MockTransport(handler)
        response = self.client.post(
            f"/v1/organizations/{ORG_ID}/tasks",
            json={
                "title": "Prepare quarterly analysis",
                "description": "Analyze the provided quarterly business figures.",
                "requested_departments": ["finance", "business"],
            },
        )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(seen["method"], "POST")
        self.assertEqual(seen["path"], "/rest/v1/rpc/create_organization_task")
        self.assertIn('"p_idempotency_key":"test-key-00000001"', seen["body"])
        self.assertEqual(seen["authorization"], "Bearer verified-access-token")
        self.assertEqual(seen["apikey"], "sb_publishable_test")
        self.assertIn("p_organization_id", seen["body"])
        self.assertNotIn("created_by", seen["body"])
        self.assertEqual(response.json()["execution"], "not_started")
        self.assertEqual(response.json()["task"]["id"], TASK_ID)

    def test_create_task_returns_existing_record_for_idempotent_replay(self):
        app.state.supabase_tasks_transport = httpx.MockTransport(
            lambda request: httpx.Response(200, json=[{
                "id": TASK_ID,
                "organization_id": ORG_ID,
                "title": "Prepare quarterly analysis",
                "requested_departments": ["finance"],
                "status": "running",
                "created_at": "2026-11-29T00:00:00+00:00",
                "replayed": True,
            }])
        )
        response = self.client.post(
            f"/v1/organizations/{ORG_ID}/tasks",
            json={
                "title": "Prepare quarterly analysis",
                "description": "Analyze the provided quarterly business figures.",
                "requested_departments": ["finance"],
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["task"]["id"], TASK_ID)
        self.assertTrue(response.json()["idempotent_replay"])
        self.assertEqual(response.json()["execution"], "already_recorded")

    def test_create_task_returns_rate_limit_when_monthly_quota_is_exhausted(self):
        app.state.supabase_tasks_transport = httpx.MockTransport(
            lambda request: httpx.Response(200, json=[{
                "id": None,
                "organization_id": ORG_ID,
                "title": "Prepare quarterly analysis",
                "requested_departments": ["finance"],
                "status": None,
                "created_at": None,
                "replayed": False,
                "quota_code": "MONTHLY_TASK_LIMIT",
            }])
        )
        response = self.client.post(
            f"/v1/organizations/{ORG_ID}/tasks",
            json={
                "title": "Prepare quarterly analysis",
                "description": "Analyze the provided quarterly business figures.",
                "requested_departments": ["finance"],
            },
        )
        self.assertEqual(response.status_code, 429)
        self.assertIn("Monthly task limit", response.json()["detail"])

    def test_create_task_blocks_when_monthly_ai_budget_is_reached(self):
        app.state.supabase_tasks_transport = httpx.MockTransport(
            lambda request: httpx.Response(200, json=[{
                "id": None,
                "organization_id": ORG_ID,
                "title": "Prepare quarterly analysis",
                "requested_departments": ["finance"],
                "status": None,
                "created_at": None,
                "replayed": False,
                "quota_code": "MONTHLY_AI_BUDGET_LIMIT",
            }])
        )
        response = self.client.post(
            f"/v1/organizations/{ORG_ID}/tasks",
            json={
                "title": "Prepare quarterly analysis",
                "description": "Analyze the provided quarterly business figures.",
                "requested_departments": ["finance"],
            },
        )
        self.assertEqual(response.status_code, 429)
        self.assertIn("AI cost budget", response.json()["detail"])

    def test_create_task_fails_closed_when_usage_has_no_verified_price(self):
        app.state.supabase_tasks_transport = httpx.MockTransport(
            lambda request: httpx.Response(200, json=[{
                "id": None,
                "organization_id": ORG_ID,
                "title": "Prepare quarterly analysis",
                "requested_departments": ["finance"],
                "status": None,
                "created_at": None,
                "replayed": False,
                "quota_code": "UNPRICED_AI_USAGE_REVIEW",
            }])
        )
        response = self.client.post(
            f"/v1/organizations/{ORG_ID}/tasks",
            json={
                "title": "Prepare quarterly analysis",
                "description": "Analyze the provided quarterly business figures.",
                "requested_departments": ["finance"],
            },
        )
        self.assertEqual(response.status_code, 503)
        self.assertIn("no verified model price", response.json()["detail"])

    def test_create_task_returns_payment_required_for_inactive_subscription(self):
        app.state.supabase_tasks_transport = httpx.MockTransport(
            lambda request: httpx.Response(200, json=[{
                "id": None,
                "organization_id": ORG_ID,
                "title": "Prepare quarterly analysis",
                "requested_departments": [],
                "status": None,
                "created_at": None,
                "replayed": False,
                "quota_code": "SUBSCRIPTION_INACTIVE",
            }])
        )
        response = self.client.post(
            f"/v1/organizations/{ORG_ID}/tasks",
            json={
                "title": "Prepare quarterly analysis",
                "description": "Analyze the provided quarterly business figures.",
                "requested_departments": [],
            },
        )
        self.assertEqual(response.status_code, 402)

    def test_create_task_requires_an_idempotency_key(self):
        response = self.client.post(
            f"/v1/organizations/{ORG_ID}/tasks",
            headers={"Idempotency-Key": ""},
            json={
                "title": "Prepare analysis",
                "description": "Analyze the provided business figures carefully.",
                "requested_departments": [],
            },
        )
        self.assertEqual(response.status_code, 422)
    def test_create_task_rejects_unknown_department(self):
        response = self.client.post(
            f"/v1/organizations/{ORG_ID}/tasks",
            json={
                "title": "Prepare analysis",
                "description": "Analyze the provided business figures carefully.",
                "requested_departments": ["unknown"],
            },
        )
        self.assertEqual(response.status_code, 422)

    def test_create_task_rejects_duplicate_departments(self):
        response = self.client.post(
            f"/v1/organizations/{ORG_ID}/tasks",
            json={
                "title": "Prepare analysis",
                "description": "Analyze the provided business figures carefully.",
                "requested_departments": ["finance", "finance"],
            },
        )
        self.assertEqual(response.status_code, 422)

    def test_create_task_rejects_blank_title(self):
        response = self.client.post(
            f"/v1/organizations/{ORG_ID}/tasks",
            json={
                "title": "   ",
                "description": "Analyze the provided business figures carefully.",
                "requested_departments": [],
            },
        )
        self.assertEqual(response.status_code, 422)

    def test_create_task_does_not_expose_provider_error_body(self):
        app.state.supabase_tasks_transport = httpx.MockTransport(
            lambda request: httpx.Response(400, text="sensitive SQL detail and user data")
        )
        response = self.client.post(
            f"/v1/organizations/{ORG_ID}/tasks",
            json={
                "title": "Prepare analysis",
                "description": "Analyze the provided business figures carefully.",
                "requested_departments": [],
            },
        )
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("sensitive", response.text)

    def test_cancel_pending_task_uses_authorized_database_rpc(self):
        seen = {}
        def handler(request):
            seen["path"] = request.url.path
            seen["body"] = request.read().decode()
            seen["authorization"] = request.headers.get("authorization")
            return httpx.Response(200, json="cancelled")
        app.state.supabase_tasks_transport = httpx.MockTransport(handler)
        response = self.client.delete(f"/v1/organizations/{ORG_ID}/tasks/{TASK_ID}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "cancelled")
        self.assertEqual(seen["path"], "/rest/v1/rpc/cancel_organization_task")
        self.assertIn(ORG_ID, seen["body"])
        self.assertIn(TASK_ID, seen["body"])
        self.assertEqual(seen["authorization"], "Bearer verified-access-token")

    def test_cancel_running_task_returns_conflict(self):
        app.state.supabase_tasks_transport = httpx.MockTransport(
            lambda request: httpx.Response(200, json="ALREADY_RUNNING")
        )
        response = self.client.delete(f"/v1/organizations/{ORG_ID}/tasks/{TASK_ID}")
        self.assertEqual(response.status_code, 409)

    def test_cancel_missing_task_returns_not_found(self):
        app.state.supabase_tasks_transport = httpx.MockTransport(
            lambda request: httpx.Response(200, json="NOT_FOUND")
        )
        response = self.client.delete(f"/v1/organizations/{ORG_ID}/tasks/{TASK_ID}")
        self.assertEqual(response.status_code, 404)
    def test_usage_summary_is_scoped_to_organization_and_aggregates_tokens(self):
        seen = {}

        def handler(request):
            seen["path"] = request.url.path
            seen["query"] = request.url.query.decode()
            seen["authorization"] = request.headers.get("authorization")
            return httpx.Response(200, json=[{
                "provider": "groq",
                "model": "test-model",
                "agent": "finance_analyst",
                "prompt_tokens": 100,
                "completion_tokens": 25,
                "total_tokens": 125,
                "cost_usd": "0.000030000000",
                "created_at": "2026-11-29T00:00:00+00:00",
                "task_id": TASK_ID,
            }, {
                "provider": "gemini",
                "model": "test-model-2",
                "agent": "finance_manager",
                "prompt_tokens": 40,
                "completion_tokens": 10,
                "total_tokens": 50,
                "cost_usd": "0.000067500000",
                "created_at": "2026-11-29T00:01:00+00:00",
                "task_id": TASK_ID,
            }])

        app.state.supabase_tasks_transport = httpx.MockTransport(handler)
        response = self.client.get(f"/v1/organizations/{ORG_ID}/tasks/usage")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["totals"]["prompt_tokens"], 140)
        self.assertEqual(body["totals"]["completion_tokens"], 35)
        self.assertEqual(body["totals"]["total_tokens"], 175)
        self.assertEqual(body["by_provider"]["groq"]["requests"], 1)
        self.assertEqual(body["by_provider"]["gemini"]["total_tokens"], 50)
        self.assertEqual(body["by_agent"]["finance_analyst"]["total_tokens"], 125)
        self.assertEqual(body["by_agent"]["finance_manager"]["requests"], 1)
        self.assertTrue(body["cost_complete"])
        self.assertEqual(body["priced_event_count"], 2)
        self.assertEqual(body["unpriced_event_count"], 0)
        self.assertEqual(body["cost_usd"], "0.000097500000")
        self.assertEqual(seen["path"], "/rest/v1/organization_task_usage_events")
        self.assertIn(f"organization_id=eq.{ORG_ID}", seen["query"])
        self.assertEqual(seen["authorization"], "Bearer verified-access-token")

    def test_usage_cost_is_incomplete_when_history_is_truncated(self):
        app.state.supabase_tasks_transport = httpx.MockTransport(
            lambda request: httpx.Response(200, json=[{
                "provider": "groq",
                "model": "openai/gpt-oss-120b",
                "agent": "finance_analyst",
                "prompt_tokens": 10,
                "completion_tokens": 5,
                "total_tokens": 15,
                "cost_usd": "0.000001000000",
                "created_at": "2026-11-29T00:00:00+00:00",
                "task_id": TASK_ID,
            }])
        )
        response = self.client.get(f"/v1/organizations/{ORG_ID}/tasks/usage?limit=1")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body["truncated"])
        self.assertFalse(body["cost_complete"])
        self.assertIsNone(body["cost_usd"])
        self.assertIn("event limit", body["cost_note"])

    def test_usage_cost_is_incomplete_when_a_model_has_no_verified_price(self):
        app.state.supabase_tasks_transport = httpx.MockTransport(
            lambda request: httpx.Response(200, json=[{
                "provider": "openrouter",
                "model": "unpriced-model",
                "agent": "finance_analyst",
                "prompt_tokens": 10,
                "completion_tokens": 5,
                "total_tokens": 15,
                "cost_usd": None,
                "created_at": "2026-11-29T00:00:00+00:00",
                "task_id": TASK_ID,
            }])
        )
        response = self.client.get(f"/v1/organizations/{ORG_ID}/tasks/usage")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertFalse(body["cost_complete"])
        self.assertEqual(body["priced_event_count"], 0)
        self.assertEqual(body["unpriced_event_count"], 1)
        self.assertIsNone(body["cost_usd"])
        self.assertIn("incomplete", body["cost_note"])

    def test_list_tasks_uses_organization_filter_and_renders_rls_results(self):
        seen = {}

        def handler(request):
            seen["path"] = request.url.path
            seen["query"] = request.url.query.decode()
            return httpx.Response(200, json=[{
                "id": TASK_ID,
                "organization_id": ORG_ID,
                "created_by": "verified-user",
                "title": "Prepare quarterly analysis",
                "description": "Analyze the provided quarterly business figures.",
                "requested_departments": ["finance"],
                "status": "submitted",
                "created_at": "2026-11-29T00:00:00+00:00",
                "updated_at": "2026-11-29T00:00:00+00:00",
            }])

        app.state.supabase_tasks_transport = httpx.MockTransport(handler)
        response = self.client.get(f"/v1/organizations/{ORG_ID}/tasks?limit=25")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(seen["path"], "/rest/v1/organization_tasks")
        self.assertIn(f"organization_id=eq.{ORG_ID}", seen["query"])
        self.assertIn("limit=25", seen["query"])
        self.assertEqual(len(response.json()["tasks"]), 1)

    def test_list_tasks_limit_is_bounded(self):
        response = self.client.get(f"/v1/organizations/{ORG_ID}/tasks?limit=1000")
        self.assertEqual(response.status_code, 422)

    def test_get_task_result_returns_completed_result_through_rls_scoped_jwt(self):
        seen = {}

        def handler(request):
            seen["authorization"] = request.headers.get("authorization")
            seen["path"] = request.url.path
            seen["query"] = request.url.query.decode()
            return httpx.Response(200, json=[{
                "id": TASK_ID,
                "status": "completed",
                "result": {"overall_status": "REVIEW_REQUIRED", "results": []},
                "error_code": None,
            }])

        app.state.supabase_tasks_transport = httpx.MockTransport(handler)
        response = self.client.get(
            f"/v1/organizations/{ORG_ID}/tasks/{TASK_ID}/result"
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "completed")
        self.assertEqual(response.json()["result"]["overall_status"], "REVIEW_REQUIRED")
        self.assertEqual(seen["authorization"], "Bearer verified-access-token")
        self.assertEqual(seen["path"], "/rest/v1/organization_tasks")
        self.assertIn("result", seen["query"])
        self.assertIn(f"id=eq.{TASK_ID}", seen["query"])
        self.assertIn(f"organization_id=eq.{ORG_ID}", seen["query"])

    def test_get_task_result_hides_result_until_execution_completes(self):
        app.state.supabase_tasks_transport = httpx.MockTransport(
            lambda request: httpx.Response(200, json=[{
                "id": TASK_ID,
                "status": "running",
                "result": None,
                "error_code": None,
            }])
        )
        response = self.client.get(
            f"/v1/organizations/{ORG_ID}/tasks/{TASK_ID}/result"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "running")
        self.assertIsNone(response.json()["result"])

    def test_get_task_result_returns_404_for_missing_or_other_tenant_task(self):
        app.state.supabase_tasks_transport = httpx.MockTransport(
            lambda request: httpx.Response(200, json=[])
        )
        response = self.client.get(
            f"/v1/organizations/{ORG_ID}/tasks/{TASK_ID}/result"
        )
        self.assertEqual(response.status_code, 404)

    def test_task_routes_require_authentication(self):
        app.dependency_overrides.pop(require_authenticated_user, None)
        try:
            response = self.client.get(f"/v1/organizations/{ORG_ID}/tasks")
        finally:
            async def verified_user():
                return AuthenticatedUser(id="verified-user", access_token="token", publishable_key="key")
            app.dependency_overrides[require_authenticated_user] = verified_user
        self.assertEqual(response.status_code, 401)


if __name__ == "__main__":
    unittest.main()
