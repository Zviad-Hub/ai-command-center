import os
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
            os.environ,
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


if __name__ == "__main__":
    unittest.main()
