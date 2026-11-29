import os
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials

from api.auth import (
    AuthenticationError,
    AuthenticationProviderUnavailable,
    require_authenticated_user,
    verify_supabase_access_token,
)


class SupabaseTokenVerificationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.env = patch.dict(
            os.environ,
            {
                "SUPABASE_URL": "https://example.supabase.co",
                "SUPABASE_PUBLISHABLE_KEY": "sb_publishable_test_key",
            },
            clear=False,
        )
        self.env.start()

    def tearDown(self):
        self.env.stop()

    async def test_dependency_maps_invalid_token_to_401(self):
        credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials="bad")
        with patch("api.auth.verify_supabase_access_token", new=AsyncMock(side_effect=AuthenticationError())):
            with self.assertRaises(HTTPException) as caught:
                await require_authenticated_user(credentials)
        self.assertEqual(caught.exception.status_code, 401)

    async def test_dependency_maps_provider_outage_to_503(self):
        credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials="valid")
        with patch("api.auth.verify_supabase_access_token", new=AsyncMock(side_effect=AuthenticationProviderUnavailable())):
            with self.assertRaises(HTTPException) as caught:
                await require_authenticated_user(credentials)
        self.assertEqual(caught.exception.status_code, 503)

    async def test_dependency_returns_verified_user(self):
        credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials="valid")
        with patch("api.auth.verify_supabase_access_token", new=AsyncMock(return_value=type("User", (), {"id": "u-1"})())):
            user = await require_authenticated_user(credentials)
        self.assertEqual(user.id, "u-1")

    async def test_valid_token_returns_canonical_user_id(self):
        def handler(request):
            self.assertEqual(request.url.path, "/auth/v1/user")
            self.assertEqual(request.headers["apikey"], "sb_publishable_test_key")
            self.assertEqual(request.headers["authorization"], "Bearer valid-token")
            return httpx.Response(200, json={"id": "user-123"})

        transport = httpx.MockTransport(handler)
        user = await verify_supabase_access_token("valid-token", transport=transport)
        self.assertEqual(user.id, "user-123")

    async def test_invalid_token_is_rejected(self):
        transport = httpx.MockTransport(
            lambda request: httpx.Response(401, json={"message": "invalid"})
        )
        with self.assertRaises(AuthenticationError):
            await verify_supabase_access_token("bad-token", transport=transport)

    async def test_provider_error_fails_closed_as_unavailable(self):
        transport = httpx.MockTransport(
            lambda request: httpx.Response(503, json={"message": "offline"})
        )
        with self.assertRaises(AuthenticationProviderUnavailable):
            await verify_supabase_access_token("valid-token", transport=transport)

    async def test_network_failure_fails_closed(self):
        def handler(request):
            raise httpx.ConnectError("offline")

        transport = httpx.MockTransport(handler)
        with self.assertRaises(AuthenticationProviderUnavailable):
            await verify_supabase_access_token("valid-token", transport=transport)

    async def test_missing_provider_configuration_fails_closed(self):
        with patch.dict(os.environ, {"SUPABASE_URL": "", "SUPABASE_PUBLISHABLE_KEY": ""}):
            with self.assertRaises(AuthenticationProviderUnavailable):
                await verify_supabase_access_token("valid-token")

    async def test_non_https_provider_url_is_rejected(self):
        with patch.dict(
            os.environ,
            {
                "SUPABASE_URL": "http://example.supabase.co",
                "SUPABASE_PUBLISHABLE_KEY": "sb_publishable_test_key",
            },
        ):
            with self.assertRaises(AuthenticationProviderUnavailable):
                await verify_supabase_access_token("valid-token")

    async def test_malformed_provider_identity_fails_closed(self):
        transport = httpx.MockTransport(
            lambda request: httpx.Response(200, json={"id": 123})
        )
        with self.assertRaises(AuthenticationProviderUnavailable):
            await verify_supabase_access_token("valid-token", transport=transport)

    async def test_empty_token_is_rejected_before_provider_call(self):
        with self.assertRaises(AuthenticationError):
            await verify_supabase_access_token("  ")

    async def test_token_with_header_injection_characters_is_rejected(self):
        with self.assertRaises(AuthenticationError):
            await verify_supabase_access_token("token\\r\\nInjected: true")

    async def test_oversized_token_is_rejected(self):
        with self.assertRaises(AuthenticationError):
            await verify_supabase_access_token("x" * 8193)


if __name__ == "__main__":
    unittest.main()
