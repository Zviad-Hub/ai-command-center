import unittest

from fastapi.testclient import TestClient

from api.app import app
from api.auth import AuthenticatedUser, require_authenticated_user


class ApiHealthTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)

    def test_liveness_reports_process_alive(self):
        response = self.client.get("/health/live")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "alive"})
        self.assertEqual(response.headers["x-content-type-options"], "nosniff")
        self.assertEqual(response.headers["x-frame-options"], "DENY")
        self.assertEqual(response.headers["referrer-policy"], "no-referrer")
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.headers["cross-origin-resource-policy"], "same-origin")

    def test_readiness_fails_closed_until_security_and_infrastructure_exist(self):
        response = self.client.get("/health/ready")
        self.assertEqual(response.status_code, 503)
        body = response.json()
        self.assertEqual(body["status"], "not_ready")
        self.assertEqual(
            set(body["checks"]),
            {"authentication", "tenant_isolation", "database", "task_queue"},
        )
        self.assertEqual(
            body["checks"]["authentication"],
            "integration_added_not_production_configured",
        )
        self.assertEqual(
            body["checks"]["tenant_isolation"],
            "database_rls_migration_added_not_production_verified",
        )
        self.assertEqual(body["checks"]["database"], "not_implemented")
        self.assertEqual(
            body["checks"]["task_queue"],
            "durable_queue_added_worker_requires_production_deployment",
        )

    def test_current_user_requires_bearer_authentication(self):
        response = self.client.get("/v1/me")
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.headers["www-authenticate"], "Bearer")

    def test_current_user_returns_only_verified_identity(self):
        async def verified_user():
            return AuthenticatedUser(id="verified-user-123")

        app.dependency_overrides[require_authenticated_user] = verified_user
        try:
            response = self.client.get("/v1/me")
        finally:
            app.dependency_overrides.pop(require_authenticated_user, None)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"user_id": "verified-user-123"})

    def test_customer_dashboard_and_assets_are_served_with_same_origin_csp(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("AI Command Center", response.text)
        policy = response.headers["content-security-policy"]
        self.assertIn("script-src 'self'", policy)
        self.assertIn("style-src 'self'", policy)
        self.assertNotIn("unsafe-inline", policy)
        self.assertNotIn("unsafe-eval", policy)

        script = self.client.get("/static/app.js")
        stylesheet = self.client.get("/static/styles.css")
        self.assertEqual(script.status_code, 200)
        self.assertIn("apiRequest", script.text)
        self.assertNotIn("innerHTML", script.text)
        self.assertNotIn("localStorage", script.text)
        self.assertNotIn("sessionStorage", script.text)
        self.assertEqual(stylesheet.status_code, 200)
        self.assertIn("--surface", stylesheet.text)

    def test_api_docs_are_not_exposed_by_default(self):
        for path in ("/docs", "/redoc", "/openapi.json"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 404)


if __name__ == "__main__":
    unittest.main()
