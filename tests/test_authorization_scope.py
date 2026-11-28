import unittest
from datetime import datetime, timedelta, timezone

from authorization_scope import (
    AuthorizationEvidence, ScopeAsset, ScopeValidationError,
    active_testing_is_available, create_dns_challenge, evaluate_authorization,
    validate_scope, verify_dns_challenge,
)


class DNSChallengeTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 11, 29, 10, 0, tzinfo=timezone.utc)

    def test_creates_domain_bound_txt_record(self):
        challenge = create_dns_challenge("HTTPS://WWW.Example.ge/path", now=self.now)
        self.assertEqual(challenge.domain, "www.example.ge")
        self.assertEqual(challenge.record_name, "_ai-command-center-challenge.www.example.ge")
        self.assertTrue(challenge.record_value.startswith("ai-command-center-verification="))
        self.assertEqual(challenge.expires_at, self.now + timedelta(minutes=15))

    def test_tokens_are_random_and_independent(self):
        first = create_dns_challenge("example.ge", now=self.now)
        second = create_dns_challenge("example.ge", now=self.now)
        self.assertNotEqual(first.record_value, second.record_value)
        self.assertNotEqual(first.token_hash, second.token_hash)

    def test_verifies_matching_txt_record(self):
        challenge = create_dns_challenge("example.ge", now=self.now)
        self.assertTrue(verify_dns_challenge(
            challenge, "EXAMPLE.GE.",
            ["google-site-verification=unrelated", challenge.record_value],
            now=self.now,
        ))

    def test_rejects_wrong_txt_value(self):
        challenge = create_dns_challenge("example.ge", now=self.now)
        self.assertFalse(verify_dns_challenge(
            challenge, "example.ge", ["ai-command-center-verification=forged"], now=self.now
        ))

    def test_rejects_wrong_domain(self):
        challenge = create_dns_challenge("example.ge", now=self.now)
        self.assertFalse(verify_dns_challenge(
            challenge, "other.example.ge", [challenge.record_value], now=self.now
        ))

    def test_rejects_expired_challenge(self):
        challenge = create_dns_challenge("example.ge", now=self.now, ttl_minutes=2)
        self.assertFalse(verify_dns_challenge(
            challenge, "example.ge", [challenge.record_value],
            now=self.now + timedelta(minutes=2),
        ))

    def test_rejects_malformed_or_naive_times(self):
        challenge = create_dns_challenge("example.ge", now=self.now)
        self.assertFalse(verify_dns_challenge(
            challenge, "example.ge", [challenge.record_value],
            now=datetime(2026, 11, 29, 10, 0),
        ))
        with self.assertRaises(ValueError):
            create_dns_challenge("example.ge", now=datetime(2026, 11, 29, 10, 0))

    def test_rejects_invalid_ttl(self):
        for ttl in (0, -1, 1441, True, 1.5):
            with self.subTest(ttl=ttl), self.assertRaises(ValueError):
                create_dns_challenge("example.ge", now=self.now, ttl_minutes=ttl)

    def test_storage_record_never_contains_plaintext_challenge(self):
        challenge = create_dns_challenge("example.ge", now=self.now)
        stored = challenge.storage_record()
        self.assertNotIn("record_value", stored)
        self.assertNotIn(challenge.record_value, repr(stored))
        self.assertEqual(stored["token_hash"], challenge.token_hash)

    def test_rejects_invalid_domain(self):
        with self.assertRaises(ScopeValidationError):
            create_dns_challenge("*.example.ge", now=self.now)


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
        for value in ("example", "https://user:pass@example.ge", "example.ge:8443", "https://example.ge:bad"):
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
            AuthorizationEvidence("owner", True, verified_domains=("example.ge",)),
        )
        self.assertEqual(decision.status, "PENDING_EVIDENCE")
        self.assertTrue(any("Human scope" in reason for reason in decision.reasons))

    def test_owner_with_verified_domain_and_human_review_can_do_passive_review(self):
        decision = evaluate_authorization(
            [ScopeAsset("domain", "example.ge")],
            ["source_code_review", "configuration_review"],
            AuthorizationEvidence("owner", True, verified_domains=("example.ge",), reviewed_by_human=True),
        )
        self.assertEqual(decision.status, "READY_FOR_PASSIVE_REVIEW")
        self.assertTrue(decision.passive_review_allowed)
        self.assertFalse(decision.active_testing_allowed)

    def test_third_party_requires_written_permission_and_human_review(self):
        evidence = AuthorizationEvidence(
            "third_party", True, written_permission_reference="permission-record-123",
            written_permission_assets=(ScopeAsset("domain", "client.example"),),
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
                "company_authorized", True, verified_domains=("company.example",), reviewed_by_human=True
            ),
        )
        self.assertEqual(decision.status, "REVIEW_REQUIRED")
        self.assertTrue(any("administrator" in reason for reason in decision.reasons))

    def test_non_domain_assets_need_written_permission_for_owner_claim(self):
        decision = evaluate_authorization(
            [ScopeAsset("ip_address", "192.0.2.10")], ["passive_document_review"],
            AuthorizationEvidence("owner", True, reviewed_by_human=True),
        )
        self.assertEqual(decision.status, "REVIEW_REQUIRED")
        self.assertTrue(any("ip address" in reason for reason in decision.reasons))


    def test_owner_must_verify_each_exact_domain(self):
        decision = evaluate_authorization(
            [ScopeAsset("domain", "one.example"), ScopeAsset("domain", "two.example")],
            ["source_code_review"],
            AuthorizationEvidence(
                "owner", True, verified_domains=("one.example",), reviewed_by_human=True
            ),
        )
        self.assertEqual(decision.status, "REVIEW_REQUIRED")
        self.assertTrue(any("two.example" in reason for reason in decision.reasons))

    def test_one_written_permission_reference_does_not_cover_unlisted_assets(self):
        decision = evaluate_authorization(
            [ScopeAsset("domain", "one.example"), ScopeAsset("domain", "two.example")],
            ["passive_document_review"],
            AuthorizationEvidence(
                "third_party", True, written_permission_reference="permission-record-123",
                written_permission_assets=(ScopeAsset("domain", "one.example"),),
                reviewed_by_human=True,
            ),
        )
        self.assertEqual(decision.status, "REVIEW_REQUIRED")
        self.assertTrue(any("two.example" in reason for reason in decision.reasons))

    def test_company_admin_approval_is_bound_to_exact_asset(self):
        decision = evaluate_authorization(
            [ScopeAsset("domain", "requested.example")],
            ["configuration_review"],
            AuthorizationEvidence(
                "company_authorized", True,
                organization_admin_approved_assets=(ScopeAsset("domain", "other.example"),),
                reviewed_by_human=True,
            ),
        )
        self.assertEqual(decision.status, "REVIEW_REQUIRED")
        self.assertTrue(any("requested.example" in reason for reason in decision.reasons))

    def test_company_admin_approval_for_exact_asset_passes(self):
        decision = evaluate_authorization(
            [ScopeAsset("domain", "company.example")],
            ["configuration_review"],
            AuthorizationEvidence(
                "company_authorized", True,
                organization_admin_approved_assets=(ScopeAsset("domain", "company.example"),),
                reviewed_by_human=True,
            ),
        )
        self.assertEqual(decision.status, "READY_FOR_PASSIVE_REVIEW")

    def test_owner_ip_permission_must_name_exact_ip(self):
        decision = evaluate_authorization(
            [ScopeAsset("ip_address", "192.0.2.10")],
            ["passive_document_review"],
            AuthorizationEvidence(
                "owner", True, written_permission_reference="signed-record",
                written_permission_assets=(ScopeAsset("ip_address", "192.0.2.11"),),
                reviewed_by_human=True,
            ),
        )
        self.assertEqual(decision.status, "REVIEW_REQUIRED")
        self.assertTrue(any("192.0.2.10" in reason for reason in decision.reasons))

    def test_owner_ip_with_exact_written_permission_passes(self):
        decision = evaluate_authorization(
            [ScopeAsset("ip_address", "192.0.2.10")],
            ["passive_document_review"],
            AuthorizationEvidence(
                "owner", True, written_permission_reference="signed-record",
                written_permission_assets=(ScopeAsset("ip_address", "192.0.2.10"),),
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
            "third_party", True, written_permission_reference="record",
            written_permission_assets=(ScopeAsset("domain", "example.ge"),), reviewed_by_human=True,
            expires_at=datetime.now(timezone.utc) - timedelta(days=1),
        )
        revoked = AuthorizationEvidence("third_party", True, revoked=True)
        for evidence, expected in ((expired, "EXPIRED"), (revoked, "REVOKED")):
            decision = evaluate_authorization(
                [ScopeAsset("domain", "example.ge")], ["passive_document_review"], evidence
            )
            self.assertEqual(decision.status, expected)
            self.assertFalse(decision.passive_review_allowed)


    def test_naive_authorization_evaluation_time_fails_closed(self):
        decision = evaluate_authorization(
            [ScopeAsset("domain", "example.ge")],
            ["source_code_review"],
            AuthorizationEvidence("owner", True, verified_domains=("example.ge",), reviewed_by_human=True),
            now=datetime(2026, 11, 29, 10, 0),
        )
        self.assertEqual(decision.status, "REVIEW_REQUIRED")
        self.assertFalse(decision.passive_review_allowed)
        self.assertTrue(any("evaluation time" in reason for reason in decision.reasons))


    def test_string_attestation_cannot_be_treated_as_boolean_consent(self):
        decision = evaluate_authorization(
            [ScopeAsset("domain", "example.ge")],
            ["source_code_review"],
            AuthorizationEvidence(
                "owner", "false", verified_domains=("example.ge",), reviewed_by_human=True
            ),
        )
        self.assertEqual(decision.status, "REVIEW_REQUIRED")
        self.assertFalse(decision.passive_review_allowed)
        self.assertTrue(any("attestation must be a verified boolean" in reason for reason in decision.reasons))

    def test_string_human_review_cannot_be_treated_as_approval(self):
        decision = evaluate_authorization(
            [ScopeAsset("domain", "example.ge")],
            ["source_code_review"],
            AuthorizationEvidence(
                "owner", True, verified_domains=("example.ge",), reviewed_by_human="true"
            ),
        )
        self.assertEqual(decision.status, "PENDING_EVIDENCE")
        self.assertFalse(decision.passive_review_allowed)
        self.assertTrue(any("Human scope" in reason for reason in decision.reasons))

    def test_malformed_expiry_and_revocation_types_fail_closed(self):
        malformed_expiry = AuthorizationEvidence(
            "owner", True, verified_domains=("example.ge",), reviewed_by_human=True,
            expires_at="tomorrow",
        )
        malformed_revocation = AuthorizationEvidence(
            "owner", True, verified_domains=("example.ge",), reviewed_by_human=True,
            revoked="false",
        )
        for evidence in (malformed_expiry, malformed_revocation):
            decision = evaluate_authorization(
                [ScopeAsset("domain", "example.ge")], ["source_code_review"], evidence
            )
            self.assertEqual(decision.status, "REVIEW_REQUIRED")
            self.assertFalse(decision.passive_review_allowed)

    def test_active_testing_is_never_available(self):
        self.assertFalse(active_testing_is_available())


if __name__ == "__main__":
    unittest.main()
