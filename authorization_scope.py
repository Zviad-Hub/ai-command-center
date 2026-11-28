"""Fail-closed authorization and scope policy for the Pentester department.

This module does not verify DNS, store uploaded documents, authenticate users, or
perform security testing. It evaluates evidence metadata supplied by a trusted
application layer. DNS/HTTP proof establishes control of a domain only; it is not
proof of legal authority over related hosting, IP ranges, cloud accounts, or apps.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import ipaddress
import re
from typing import Iterable
from urllib.parse import urlsplit

ALLOWED_REVIEW_METHODS = frozenset({
    "passive_document_review", "source_code_review", "configuration_review",
})
FORBIDDEN_ACTIVE_METHODS = frozenset({
    "port_scanning", "vulnerability_scanning", "probing", "exploitation",
    "credential_testing", "load_testing", "persistence", "data_exfiltration",
})
RELATIONSHIPS = frozenset({"owner", "company_authorized", "third_party"})
ASSET_TYPES = frozenset({"domain", "ip_address", "mobile_app", "cloud_resource"})
APP_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{1,199}$")


class ScopeValidationError(ValueError):
    """Raised when an asset or requested method is unsafe or ambiguous."""


@dataclass(frozen=True)
class ScopeAsset:
    asset_type: str
    identifier: str

    def normalized(self) -> "ScopeAsset":
        kind = str(self.asset_type or "").strip().lower()
        raw = str(self.identifier or "").strip()
        if kind not in ASSET_TYPES:
            raise ScopeValidationError("Unsupported asset type.")
        if not raw:
            raise ScopeValidationError("Asset identifier is required.")
        if "*" in raw:
            raise ScopeValidationError("Wildcard scope is not allowed.")

        if kind == "domain":
            candidate = raw
            if "://" in candidate:
                parsed = urlsplit(candidate)
                if parsed.scheme not in {"http", "https"} or not parsed.hostname:
                    raise ScopeValidationError("Use a valid HTTP(S) domain URL.")
                if parsed.username or parsed.password or parsed.port:
                    raise ScopeValidationError("Credentials and custom ports are not valid domain scope.")
                if parsed.query or parsed.fragment:
                    raise ScopeValidationError("Query strings and fragments are not valid asset identifiers.")
                candidate = parsed.hostname
            candidate = candidate.rstrip(".").lower()
            try:
                candidate = candidate.encode("idna").decode("ascii")
            except UnicodeError as exc:
                raise ScopeValidationError("Invalid internationalized domain name.") from exc
            if len(candidate) > 253 or "." not in candidate:
                raise ScopeValidationError("Enter a fully qualified domain name.")
            labels = candidate.split(".")
            if any(not label or len(label) > 63 or label.startswith("-")
                   or label.endswith("-") or not re.fullmatch(r"[a-z0-9-]+", label)
                   for label in labels):
                raise ScopeValidationError("Invalid domain name.")
            return ScopeAsset(kind, candidate)

        if kind == "ip_address":
            try:
                return ScopeAsset(kind, str(ipaddress.ip_address(raw)))
            except ValueError as exc:
                raise ScopeValidationError("Enter one exact IPv4 or IPv6 address.") from exc

        if kind == "mobile_app":
            if not APP_ID_PATTERN.fullmatch(raw):
                raise ScopeValidationError("Enter an exact app/package identifier.")
            return ScopeAsset(kind, raw)

        if len(raw) > 300 or any(ch.isspace() for ch in raw):
            raise ScopeValidationError("Enter one exact cloud resource identifier.")
        return ScopeAsset(kind, raw)


@dataclass(frozen=True)
class AuthorizationEvidence:
    relationship: str
    user_attested: bool
    domain_control_verified: bool = False
    written_permission_reference: str | None = None
    organization_admin_approved: bool = False
    reviewed_by_human: bool = False
    revoked: bool = False
    expires_at: datetime | None = None


@dataclass(frozen=True)
class AuthorizationDecision:
    status: str
    reasons: tuple[str, ...]
    normalized_assets: tuple[ScopeAsset, ...]
    passive_review_allowed: bool
    active_testing_allowed: bool = False


def validate_scope(assets: Iterable[ScopeAsset], requested_methods: Iterable[str]):
    normalized = tuple(asset.normalized() for asset in assets)
    if not normalized:
        raise ScopeValidationError("At least one exact asset must be listed.")
    keys = {(asset.asset_type, asset.identifier) for asset in normalized}
    if len(keys) != len(normalized):
        raise ScopeValidationError("Duplicate assets are not allowed.")
    methods = frozenset(str(method).strip().lower() for method in requested_methods)
    if not methods:
        raise ScopeValidationError("At least one review method must be selected.")
    forbidden = methods & FORBIDDEN_ACTIVE_METHODS
    unknown = methods - ALLOWED_REVIEW_METHODS - FORBIDDEN_ACTIVE_METHODS
    if forbidden:
        raise ScopeValidationError(
            "Active testing is not available in this workflow: " + ", ".join(sorted(forbidden))
        )
    if unknown:
        raise ScopeValidationError("Unsupported review method: " + ", ".join(sorted(unknown)))
    return normalized, tuple(sorted(methods))


def evaluate_authorization(
    assets: Iterable[ScopeAsset],
    requested_methods: Iterable[str],
    evidence: AuthorizationEvidence,
    *,
    now: datetime | None = None,
) -> AuthorizationDecision:
    """Evaluate readiness for human review; never grants active-testing permission."""
    normalized, _methods = validate_scope(assets, requested_methods)
    reasons: list[str] = []
    relationship = str(evidence.relationship or "").strip().lower()

    if evidence.revoked:
        return AuthorizationDecision("REVOKED", ("Authorization has been revoked.",), normalized, False)
    if relationship not in RELATIONSHIPS:
        reasons.append("The user's relationship to the asset is not specified.")
    if not evidence.user_attested:
        reasons.append("The user must explicitly attest that they are authorized to request this review.")

    current = now or datetime.now(timezone.utc)
    if evidence.expires_at is not None:
        expiry = evidence.expires_at
        if expiry.tzinfo is None:
            reasons.append("Authorization expiry must include a timezone.")
        elif expiry <= current:
            return AuthorizationDecision("EXPIRED", ("Authorization evidence has expired.",), normalized, False)

    contains_non_domain = any(asset.asset_type != "domain" for asset in normalized)
    if relationship == "owner":
        if any(asset.asset_type == "domain" for asset in normalized) and not evidence.domain_control_verified:
            reasons.append("Verify control of each domain using DNS TXT or an HTTP challenge.")
        if contains_non_domain and not evidence.written_permission_reference:
            reasons.append("Domain control does not prove authority over IPs, apps, or cloud resources; written permission is required.")
    elif relationship == "company_authorized":
        if not (evidence.written_permission_reference or evidence.organization_admin_approved):
            reasons.append("Company authorization or approval by an organization administrator is required.")
        if any(asset.asset_type == "domain" for asset in normalized) and not (
            evidence.domain_control_verified or evidence.organization_admin_approved
        ):
            reasons.append("Verify control of each in-scope domain or obtain administrator approval for the asset record.")
        if contains_non_domain and not (
            evidence.written_permission_reference or evidence.organization_admin_approved
        ):
            reasons.append("Written permission or administrator approval is required for IPs, apps, and cloud resources.")
    elif relationship == "third_party":
        if not evidence.written_permission_reference:
            reasons.append("Written permission from the asset owner is required.")
    else:
        reasons.append("A recognized authorization relationship is required.")

    if not evidence.reviewed_by_human:
        reasons.append("Human scope and authorization review is pending.")

    if reasons:
        status = "PENDING_EVIDENCE" if not evidence.reviewed_by_human else "REVIEW_REQUIRED"
        return AuthorizationDecision(status, tuple(dict.fromkeys(reasons)), normalized, False)

    return AuthorizationDecision(
        "READY_FOR_PASSIVE_REVIEW",
        ("Evidence metadata is complete; this is not legal certification or approval for active testing.",),
        normalized, True, False,
    )


def active_testing_is_available() -> bool:
    """The current Pentester workflow is permanently passive-only."""
    return False
