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
