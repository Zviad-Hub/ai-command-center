import os
import unittest
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from api.app import app
from api.auth import AuthenticatedUser, require_authenticated_user


ORG_ID = "11111111-1111-4111-8111-111111111111"


class DailyPreferencesApiTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        self.env = patch.dict(os.environ, {"SUPABASE_URL": "https://example.supabase.co"}, clear=False)
        self.env.start()

        async def verified_user():
            return AuthenticatedUser(
                id="22222222-2222-4222-8222-222222222222",
                access_token="verified-access-token",
                publishable_key="sb_publishable_test",
            )

        app.dependency_overrides[require_authenticated_user] = verified_user

    def tearDown(self):
        app.dependency_overrides.pop(require_authenticated_user, None)
        if hasattr(app.state, "supabase_preferences_transport"):
            del app.state.supabase_preferences_transport
        self.env.stop()

    def test_get_preferences_returns_daily_reports_disabled_by_default(self):
        app.state.supabase_preferences_transport = httpx.MockTransport(
            lambda request: httpx.Response(200, json=[])
        )
        response = self.client.get(f"/v1/organizations/{ORG_ID}/preferences")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["daily_reports_enabled"])

    def test_put_preferences_persists_explicit_daily_opt_out(self):
        def handler(request):
            return httpx.Response(201, json=[{
                "interested_departments": ["finance"],
                "notifications_enabled": True,
                "daily_reports_enabled": False,
                "updated_at": "2026-12-07T08:00:00+00:00",
            }])

        app.state.supabase_preferences_transport = httpx.MockTransport(handler)
        response = self.client.put(
            f"/v1/organizations/{ORG_ID}/preferences",
            json={
                "interested_departments": ["finance"],
                "notifications_enabled": True,
                "daily_reports_enabled": False,
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["daily_reports_enabled"])

    def test_put_preferences_persists_explicit_daily_opt_in(self):
        seen = {}

        def handler(request):
            seen["method"] = request.method
            seen["path"] = request.url.path
            seen["body"] = request.read().decode()
            return httpx.Response(201, json=[{
                "interested_departments": ["media", "tenders"],
                "notifications_enabled": True,
                "daily_reports_enabled": True,
                "updated_at": "2026-12-07T08:00:00+00:00",
            }])

        app.state.supabase_preferences_transport = httpx.MockTransport(handler)
        response = self.client.put(
            f"/v1/organizations/{ORG_ID}/preferences",
            json={
                "interested_departments": ["media", "tenders"],
                "notifications_enabled": True,
                "daily_reports_enabled": True,
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(seen["method"], "POST")
        self.assertEqual(seen["path"], "/rest/v1/organization_member_preferences")
        self.assertIn('"daily_reports_enabled":true', seen["body"])
        self.assertTrue(response.json()["daily_reports_enabled"])


if __name__ == "__main__":
    unittest.main()
