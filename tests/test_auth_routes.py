import os
import unittest
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from api.app import app
from api.auth import AuthenticatedUser, require_authenticated_user


class SupabaseAuthApiTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        self.environment = patch.dict(
            os.environ,
            {
                "SUPABASE_URL": "https://example-project.supabase.co",
                "SUPABASE_PUBLISHABLE_KEY": "sb_publishable_test",
            },
        )
        self.environment.start()

    def tearDown(self):
        app.dependency_overrides.pop(require_authenticated_user, None)
        if hasattr(app.state, "supabase_auth_transport"):
            del app.state.supabase_auth_transport
        self.environment.stop()

    def test_register_calls_supabase_and_returns_non_enumerating_message(self):
        def handler(request):
            self.assertEqual(request.url.path, "/auth/v1/signup")
            self.assertEqual(request.headers["apikey"], "sb_publishable_test")
            self.assertEqual(
                request.read(),
                b'{"email":"person@example.com","password":"correct-horse-battery"}',
            )
            return httpx.Response(200, json={"user": {"id": "user-1"}})

        app.state.supabase_auth_transport = httpx.MockTransport(handler)
        response = self.client.post(
            "/v1/auth/register",
            json={"email": " Person@Example.com ", "password": "correct-horse-battery"},
        )
        self.assertEqual(response.status_code, 202)
        self.assertEqual(
            response.json(),
            {"message": "If registration is available, confirmation instructions will be sent by email."},
        )

    def test_register_normalizes_existing_account_provider_error(self):
        app.state.supabase_auth_transport = httpx.MockTransport(
            lambda request: httpx.Response(400, json={"message": "User already registered"})
        )
        response = self.client.post(
            "/v1/auth/register",
            json={"email": "person@example.com", "password": "correct-horse-battery"},
        )
        self.assertEqual(response.status_code, 202)
        self.assertNotIn("registered", response.text.lower())

    def test_login_returns_only_allowlisted_session_fields(self):
        def handler(request):
            self.assertEqual(request.url.path, "/auth/v1/token")
            self.assertEqual(request.url.params["grant_type"], "password")
            self.assertEqual(request.headers["apikey"], "sb_publishable_test")
            return httpx.Response(
                200,
                json={
                    "access_token": "access-token",
                    "refresh_token": "refresh-token",
                    "expires_in": 3600,
                    "token_type": "bearer",
                    "user": {"id": "user-1"},
                    "internal_provider_field": "must-not-leak",
                },
            )

        app.state.supabase_auth_transport = httpx.MockTransport(handler)
        response = self.client.post(
            "/v1/auth/login",
            json={"email": "person@example.com", "password": "correct-horse-battery"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "session": {
                    "access_token": "access-token",
                    "refresh_token": "refresh-token",
                    "expires_in": 3600,
                    "token_type": "bearer",
                }
            },
        )

    def test_refresh_rotates_session(self):
        def handler(request):
            self.assertEqual(request.url.path, "/auth/v1/token")
            self.assertEqual(request.url.params["grant_type"], "refresh_token")
            self.assertEqual(request.read(), b'{"refresh_token":"refresh-token-value-long-enough"}')
            return httpx.Response(
                200,
                json={"access_token": "new-access", "refresh_token": "new-refresh"},
            )

        app.state.supabase_auth_transport = httpx.MockTransport(handler)
        response = self.client.post(
            "/v1/auth/refresh",
            json={"refresh_token": "refresh-token-value-long-enough"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {"session": {"access_token": "new-access", "refresh_token": "new-refresh"}},
        )

    def test_logout_uses_verified_bearer_token(self):
        async def verified_user():
            return AuthenticatedUser(
                id="verified-user",
                access_token="verified-access-token",
                publishable_key="sb_publishable_test",
            )

        app.dependency_overrides[require_authenticated_user] = verified_user

        def handler(request):
            self.assertEqual(request.url.path, "/auth/v1/logout")
            self.assertEqual(request.headers["authorization"], "Bearer verified-access-token")
            return httpx.Response(204)

        app.state.supabase_auth_transport = httpx.MockTransport(handler)
        response = self.client.post("/v1/auth/logout")
        self.assertEqual(response.status_code, 204)

    def test_invalid_email_is_rejected_before_provider_call(self):
        def handler(request):
            self.fail("provider must not be called for invalid email")
        app.state.supabase_auth_transport = httpx.MockTransport(handler)
        response = self.client.post(
            "/v1/auth/register",
            json={"email": "not-an-email", "password": "correct-horse-battery"},
        )
        self.assertEqual(response.status_code, 422)

    def test_validation_errors_never_echo_password_or_refresh_token(self):
        secret = "tiny"
        response = self.client.post(
            "/v1/auth/login",
            json={"email": "person@example.com", "password": secret},
        )
        self.assertEqual(response.status_code, 422)
        self.assertNotIn(secret, response.text)

    def test_provider_rate_limit_is_returned_as_429_without_provider_details(self):
        app.state.supabase_auth_transport = httpx.MockTransport(
            lambda request: httpx.Response(429, json={"message": "private provider detail"})
        )
        response = self.client.post(
            "/v1/auth/login",
            json={"email": "person@example.com", "password": "correct-horse-battery"},
        )
        self.assertEqual(response.status_code, 429)
        self.assertNotIn("private provider detail", response.text)


if __name__ == "__main__":
    unittest.main()
