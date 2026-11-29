import unittest

from fastapi.testclient import TestClient

from api.app import app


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
        self.assertTrue(all(value == "not_implemented" for value in body["checks"].values()))

    def test_api_docs_are_not_exposed_by_default(self):
        for path in ("/docs", "/redoc", "/openapi.json"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 404)


if __name__ == "__main__":
    unittest.main()
