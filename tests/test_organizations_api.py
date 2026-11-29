import unittest
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from api.app import app
from api.auth import AuthenticatedUser, require_authenticated_user


class OrganizationApiTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        self.environment = patch.dict(
            "os.environ",
            {"SUPABASE_URL": "https://example-project.supabase.co"},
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
        if hasattr(app.state, "supabase_transport"):
            del app.state.supabase_transport
        self.environment.stop()

    def test_list_uses_verified_user_token_and_rls_backed_endpoint(self):
        def handler(request):
            self.assertEqual(request.url.path, "/rest/v1/organizations")
            self.assertEqual(request.headers["authorization"], "Bearer verified-access-token")
            self.assertEqual(request.headers["apikey"], "sb_publishable_test")
            self.assertEqual(request.url.params["select"], "id,name,created_at")
            return httpx.Response(200, json=[{"id": "org-a", "name": "Alpha", "created_at": "2026-01-01"}])

        app.state.supabase_transport = httpx.MockTransport(handler)
        response = self.client.get("/v1/organizations")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["organizations"][0]["id"], "org-a")

    def test_create_calls_only_authenticated_rpc_with_trimmed_name(self):
        def handler(request):
            self.assertEqual(request.url.path, "/rest/v1/rpc/create_organization")
            self.assertEqual(request.headers["authorization"], "Bearer verified-access-token")
            self.assertEqual(request.read(), b'{"organization_name":"Alpha Ltd"}')
            return httpx.Response(200, json="org-created-by-database")

        app.state.supabase_transport = httpx.MockTransport(handler)
        response = self.client.post("/v1/organizations", json={"name": "  Alpha Ltd  "})
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json(), {"organization_id": "org-created-by-database"})

    def test_subscription_summary_uses_rls_scoped_plan_and_task_reads(self):
        requests_seen = []

        def handler(request):
            requests_seen.append(request.url.path)
            self.assertEqual(request.headers["authorization"], "Bearer verified-access-token")
            if request.url.path == "/rest/v1/organization_subscriptions":
                return httpx.Response(200, json=[{
                    "organization_id": "11111111-1111-4111-8111-111111111111",
                    "plan_code": "free",
                    "status": "active",
                    "current_period_start": "2026-11-01T00:00:00+00:00",
                    "current_period_end": "2026-12-01T00:00:00+00:00",
                }])
            if request.url.path == "/rest/v1/ai_subscription_plans":
                return httpx.Response(200, json=[{
                    "plan_code": "free",
                    "display_name": "Free",
                    "monthly_price_usd": "0.00",
                    "monthly_task_limit": 10,
                    "concurrent_task_limit": 1,
                    "sales_enabled": True,
                    "monthly_ai_budget_usd": "1.00",
                }])
            if request.url.path == "/rest/v1/organization_task_usage_events":
                self.assertEqual(
                    request.url.params["organization_id"],
                    "eq.11111111-1111-4111-8111-111111111111",
                )
                self.assertEqual(request.url.params["limit"], "1000")
                return httpx.Response(200, json=[
                    {"cost_usd": "0.125000000000"},
                    {"cost_usd": "0.075000000000"},
                ])
            if request.url.path == "/rest/v1/organization_tasks":
                self.assertEqual(
                    request.url.params["organization_id"],
                    "eq.11111111-1111-4111-8111-111111111111",
                )
                return httpx.Response(200, json=[
                    {"id": "task-a", "status": "completed"},
                    {"id": "task-b", "status": "running"},
                ])
            raise AssertionError(f"Unexpected PostgREST path: {request.url.path}")

        app.state.supabase_transport = httpx.MockTransport(handler)
        response = self.client.get(
            "/v1/organizations/11111111-1111-4111-8111-111111111111/subscription"
        )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["plan"]["plan_code"], "free")
        self.assertEqual(body["usage"]["monthly_tasks_used"], 2)
        self.assertEqual(body["usage"]["monthly_tasks_remaining"], 8)
        self.assertEqual(body["usage"]["active_tasks"], 1)
        self.assertTrue(body["usage"]["monthly_ai_cost_complete"])
        self.assertEqual(body["usage"]["monthly_ai_cost_usd"], "0.2000")
        self.assertEqual(body["usage"]["monthly_ai_budget_usd"], "1.00")
        self.assertEqual(body["usage"]["monthly_ai_budget_remaining_usd"], "0.80")
        self.assertEqual(
            requests_seen,
            [
                "/rest/v1/organization_subscriptions",
                "/rest/v1/ai_subscription_plans",
                "/rest/v1/organization_tasks",
                "/rest/v1/organization_task_usage_events",
            ],
        )

    def test_subscription_summary_marks_unpriced_usage_incomplete(self):
        def handler(request):
            if request.url.path == "/rest/v1/organization_subscriptions":
                return httpx.Response(200, json=[{
                    "organization_id": "11111111-1111-4111-8111-111111111111",
                    "plan_code": "free",
                    "status": "active",
                    "current_period_start": "2026-11-01T00:00:00+00:00",
                    "current_period_end": "2026-12-01T00:00:00+00:00",
                }])
            if request.url.path == "/rest/v1/ai_subscription_plans":
                return httpx.Response(200, json=[{
                    "plan_code": "free",
                    "display_name": "Free",
                    "monthly_price_usd": "0.00",
                    "monthly_task_limit": 10,
                    "concurrent_task_limit": 1,
                    "sales_enabled": True,
                    "monthly_ai_budget_usd": "1.00",
                }])
            if request.url.path == "/rest/v1/organization_tasks":
                return httpx.Response(200, json=[])
            if request.url.path == "/rest/v1/organization_task_usage_events":
                return httpx.Response(200, json=[
                    {"cost_usd": "0.250000000000"},
                    {"cost_usd": None},
                ])
            raise AssertionError(f"Unexpected PostgREST path: {request.url.path}")

        app.state.supabase_transport = httpx.MockTransport(handler)
        response = self.client.get(
            "/v1/organizations/11111111-1111-4111-8111-111111111111/subscription"
        )
        self.assertEqual(response.status_code, 200)
        usage = response.json()["usage"]
        self.assertFalse(usage["monthly_ai_cost_complete"])
        self.assertIsNone(usage["monthly_ai_cost_usd"])
        self.assertEqual(usage["monthly_ai_unpriced_events"], 1)
        self.assertIsNone(usage["monthly_ai_budget_remaining_usd"])

    def test_blank_organization_name_is_rejected(self):
        response = self.client.post("/v1/organizations", json={"name": "   "})
        self.assertEqual(response.status_code, 422)

    def test_organization_routes_require_authentication(self):
        app.dependency_overrides.pop(require_authenticated_user, None)
        response = self.client.get("/v1/organizations")
        self.assertEqual(response.status_code, 401)

    def test_list_members_is_filtered_by_organization_and_uses_user_jwt(self):
        def handler(request):
            self.assertEqual(request.url.path, "/rest/v1/organization_memberships")
            self.assertEqual(request.headers["authorization"], "Bearer verified-access-token")
            self.assertEqual(
                request.url.params["organization_id"],
                "eq.11111111-1111-4111-8111-111111111111",
            )
            return httpx.Response(200, json=[{"user_id": "member-a", "role": "owner"}])

        app.state.supabase_transport = httpx.MockTransport(handler)
        response = self.client.get(
            "/v1/organizations/11111111-1111-4111-8111-111111111111/members"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["members"][0]["role"], "owner")

    def test_update_member_role_uses_narrow_database_rpc(self):
        def handler(request):
            self.assertEqual(request.url.path, "/rest/v1/rpc/update_organization_member_role")
            self.assertEqual(request.headers["authorization"], "Bearer verified-access-token")
            self.assertEqual(
                request.read(),
                b'{"target_organization_id":"11111111-1111-4111-8111-111111111111","target_user_id":"33333333-3333-4333-8333-333333333333","new_role":"admin"}',
            )
            return httpx.Response(204)

        app.state.supabase_transport = httpx.MockTransport(handler)
        response = self.client.patch(
            "/v1/organizations/11111111-1111-4111-8111-111111111111/members/33333333-3333-4333-8333-333333333333/role",
            json={"role": "admin"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "updated"})

    def test_remove_member_uses_authorized_database_rpc(self):
        def handler(request):
            self.assertEqual(request.url.path, "/rest/v1/rpc/remove_organization_member")
            self.assertEqual(request.headers["authorization"], "Bearer verified-access-token")
            return httpx.Response(204)

        app.state.supabase_transport = httpx.MockTransport(handler)
        response = self.client.delete(
            "/v1/organizations/11111111-1111-4111-8111-111111111111/members/33333333-3333-4333-8333-333333333333"
        )
        self.assertEqual(response.status_code, 204)

    def test_invalid_member_role_is_rejected(self):
        response = self.client.patch(
            "/v1/organizations/11111111-1111-4111-8111-111111111111/members/33333333-3333-4333-8333-333333333333/role",
            json={"role": "owner"},
        )
        self.assertEqual(response.status_code, 422)


if __name__ == "__main__":
    unittest.main()
