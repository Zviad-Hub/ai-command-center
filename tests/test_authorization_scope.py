import unittest
from datetime import datetime, timedelta, timezone

from authorization_scope import (
    AuthorizationEvidence, ScopeAsset, ScopeValidationError,
    active_testing_is_available, evaluate_authorization, validate_scope,
)


class AuthorizationScopeTests(unittest.TestCase):
    def test_domain_url_is_normalized_to_exact_host(self):
        assets, methods = validate_scope(
            [ScopeAsset("domain", "https://WWW.Example.ge/path")], ["source_code_review"]
        )
        self.assertEqual(assets[0].identifier, "www.example.ge")
        self.assertEqual(methods, ("source_code_review",))

    def test_wildcard_scope_is_rejected(self):
        with self.assertRaises(ScopeValidationError):
            validate_scope([ScopeAsset("domain", "*.example.ge")], ["passive_document_review"])

    def test_invalid_or_ambiguous_domain_is_rejected(self):
        for value in ("example", "https://user:pass@example.ge", "example.ge:8443"):
            with self.subTest(value=value), self.assertRaises(ScopeValidationError):
                validate_scope([ScopeAsset("domain", value)], ["configuration_review"])

    def test_owner_requires_domain_control_and_human_review(self):
        decision = evaluate_authorization(
            [ScopeAsset("domain", "example.ge")], ["source_code_review"],
            AuthorizationEvidence("owner", True),
        )
        self.assertEqual(decision.status, "PENDING_EVIDENCE")
        self.assertFalse(decision.passive_review_allowed)
        self.assertTrue(any("DNS TXT" in reason for reason in decision.reasons))

    def test_domain_control_alone_is_not_legal_authorization(self):
        decision = evaluate_authorization(
            [ScopeAsset("domain", "example.ge")], ["source_code_review"],
            AuthorizationEvidence("owner", True, domain_control_verified=True),
        )
        self.assertEqual(decision.status, "PENDING_EVIDENCE")
        self.assertTrue(any("Human scope" in reason for reason in decision.reasons))

    def test_owner_with_verified_domain_and_human_review_can_do_passive_review(self):
        decision = evaluate_authorization(
            [ScopeAsset("domain", "example.ge")],
            ["source_code_review", "configuration_review"],
            AuthorizationEvidence("owner", True, domain_control_verified=True, reviewed_by_human=True),
        )
        self.assertEqual(decision.status, "READY_FOR_PASSIVE_REVIEW")
        self.assertTrue(decision.passive_review_allowed)
        self.assertFalse(decision.active_testing_allowed)

    def test_third_party_requires_written_permission_and_human_review(self):
        evidence = AuthorizationEvidence(
            "third_party", True, written_permission_reference="permission-record-123",
            reviewed_by_human=True,
        )
        decision = evaluate_authorization(
            [ScopeAsset("domain", "client.example")], ["passive_document_review"], evidence
        )
        self.assertEqual(decision.status, "READY_FOR_PASSIVE_REVIEW")

    def test_company_rep_needs_admin_approval_or_written_permission(self):
        decision = evaluate_authorization(
            [ScopeAsset("domain", "company.example")], ["configuration_review"],
            AuthorizationEvidence(
                "company_authorized", True, domain_control_verified=True, reviewed_by_human=True
            ),
        )
        self.assertEqual(decision.status, "REVIEW_REQUIRED")
        self.assertTrue(any("administrator" in reason for reason in decision.reasons))

    def test_non_domain_assets_need_written_permission_for_owner_claim(self):
        decision = evaluate_authorization(
            [ScopeAsset("ip_address", "192.0.2.10")], ["passive_document_review"],
            AuthorizationEvidence("owner", True, domain_control_verified=True, reviewed_by_human=True),
        )
        self.assertEqual(decision.status, "REVIEW_REQUIRED")
        self.assertTrue(any("IP" in reason for reason in decision.reasons))


    def test_company_admin_approval_can_cover_domain_without_dns_challenge(self):
        decision = evaluate_authorization(
            [ScopeAsset("domain", "company.example")], ["configuration_review"],
            AuthorizationEvidence(
                "company_authorized", True, organization_admin_approved=True,
                reviewed_by_human=True,
            ),
        )
        self.assertEqual(decision.status, "READY_FOR_PASSIVE_REVIEW")

    def test_owner_claim_for_ip_requires_and_accepts_written_permission(self):
        decision = evaluate_authorization(
            [ScopeAsset("ip_address", "192.0.2.10")], ["passive_document_review"],
            AuthorizationEvidence(
                "owner", True, written_permission_reference="signed-scope-456",
                reviewed_by_human=True,
            ),
        )
        self.assertEqual(decision.status, "READY_FOR_PASSIVE_REVIEW")

    def test_active_methods_are_rejected(self):
        with self.assertRaises(ScopeValidationError):
            validate_scope([ScopeAsset("domain", "example.ge")], ["port_scanning"])

    def test_unknown_methods_are_rejected(self):
        with self.assertRaises(ScopeValidationError):
            validate_scope([ScopeAsset("domain", "example.ge")], ["do_something"])

    def test_expired_and_revoked_authorizations_fail_closed(self):
        expired = AuthorizationEvidence(
            "third_party", True, written_permission_reference="record", reviewed_by_human=True,
            expires_at=datetime.now(timezone.utc) - timedelta(days=1),
        )
        revoked = AuthorizationEvidence("third_party", True, revoked=True)
        for evidence, expected in ((expired, "EXPIRED"), (revoked, "REVOKED")):
            decision = evaluate_authorization(
                [ScopeAsset("domain", "example.ge")], ["passive_document_review"], evidence
            )
            self.assertEqual(decision.status, expected)
            self.assertFalse(decision.passive_review_allowed)

    def test_active_testing_is_never_available(self):
        self.assertFalse(active_testing_is_available())


if __name__ == "__main__":
    unittest.main()
