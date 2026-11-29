from pathlib import Path
import unittest


class NginxDeploymentConfigTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = (
            Path(__file__).resolve().parents[1]
            / "deploy"
            / "nginx"
            / "ai-command-center.conf"
        ).read_text(encoding="utf-8")

    def test_auth_and_task_routes_have_separate_rate_limits(self):
        for zone in (
            "auth_login",
            "auth_register",
            "auth_recover",
            "auth_verify",
            "auth_refresh",
            "auth_password",
            "task_submit",
            "api_general",
        ):
            self.assertIn(f"zone={zone}", self.config)

    def test_proxy_targets_are_localhost_only(self):
        self.assertIn("proxy_pass http://127.0.0.1:8000;", self.config)
        self.assertIn("proxy_pass http://127.0.0.1:8001;", self.config)
        self.assertNotIn("proxy_pass http://api:", self.config)
        self.assertNotIn("proxy_pass http://worker:", self.config)

    def test_stripe_webhook_is_routed_to_isolated_receiver(self):
        route = self.config.split("location = /v1/billing/stripe/webhook {", 1)[1].split("}", 1)[0]
        self.assertIn("proxy_pass http://127.0.0.1:8001;", route)
        self.assertIn("limit_req zone=stripe_webhook", route)

    def test_access_log_does_not_record_query_string_tokens(self):
        self.assertIn('"$request_method $uri $server_protocol"', self.config)
        self.assertNotIn('"$request"', self.config)

    def test_rate_limit_units_use_supported_nginx_syntax(self):
        self.assertNotIn("r/h", self.config)
        for line in self.config.splitlines():
            if line.strip().startswith("limit_req_zone "):
                self.assertRegex(line, r"rate=\d+(?:\.\d+)?r/(?:s|m);$")

    def test_tls_and_rate_limit_status_are_explicit(self):
        self.assertIn("ssl_protocols TLSv1.2 TLSv1.3;", self.config)
        self.assertIn("limit_req_status 429;", self.config)
        self.assertIn("return 308 https://$host$request_uri;", self.config)


if __name__ == "__main__":
    unittest.main()
