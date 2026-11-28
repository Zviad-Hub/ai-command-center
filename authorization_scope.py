"""Fail-closed authorization and scope policy for the Pentester department.

This module provides pure policy and DNS challenge primitives. It does not
perform DNS lookups, persist challenges, authenticate users, or perform security
testing. A trusted backend must store only the challenge hash and expiry, resolve
the TXT record, enforce one-time use, and bind evidence to an authenticated tenant.
DNS/HTTP proof establishes domain control only; it is not proof of legal authority
over related hosting, IP ranges, cloud accounts, or apps.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import ipaddress
import re
import secrets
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
DNS_CHALLENGE_PREFIX = "ai-command-center-verification="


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
                try:
                    parsed_port = parsed.port
                except ValueError as exc:
                    raise ScopeValidationError("Invalid port in domain URL.") from exc
                if parsed.username or parsed.password or parsed_port is not None:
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
class DNSChallenge:
    """Challenge returned to the customer; never log or persist record_value."""

    domain: str
    record_name: str
    record_value: str = field(repr=False)
    token_hash: str
    expires_at: datetime

    def storage_record(self) -> dict:
        """Safe persistence shape: deliberately excludes the plaintext TXT value."""
        return {
            "domain": self.domain,
            "record_name": self.record_name,
            "token_hash": self.token_hash,
            "expires_at": self.expires_at.isoformat(),
        }


def create_dns_challenge(
    domain: str,
    *,
    now: datetime | None = None,
    ttl_minutes: int = 15,
) -> DNSChallenge:
    """Create a random DNS TXT challenge. DNS resolution is performed elsewhere."""
    normalized = ScopeAsset("domain", domain).normalized().identifier
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None or current.utcoffset() is None:
        raise ValueError("Challenge creation time must include a timezone.")
    if isinstance(ttl_minutes, bool) or not isinstance(ttl_minutes, int) or not 1 <= ttl_minutes <= 1440:
        raise ValueError("Challenge TTL must be between 1 and 1440 minutes.")

    token = secrets.token_urlsafe(32)
    record_value = DNS_CHALLENGE_PREFIX + token
    token_hash = hashlib.sha256(record_value.encode("utf-8")).hexdigest()
    return DNSChallenge(
        domain=normalized,
        record_name=f"_ai-command-center-challenge.{normalized}",
        record_value=record_value,
        token_hash=token_hash,
        expires_at=current.astimezone(timezone.utc) + timedelta(minutes=ttl_minutes),
    )


def verify_dns_challenge(
    challenge: DNSChallenge,
    domain: str,
    observed_txt_records: Iterable[str],
    *,
    now: datetime | None = None,
) -> bool:
    """Verify exact TXT content for the same domain before expiry.

    The caller must obtain TXT values through a trusted DNS resolver, bind the
    challenge to the authenticated tenant, and atomically consume it on success.
    """
    if not isinstance(challenge, DNSChallenge):
        return False
    try:
        normalized = ScopeAsset("domain", domain).normalized().identifier
    except ScopeValidationError:
        return False
    if not hmac.compare_digest(normalized, challenge.domain):
        return False

    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None or current.utcoffset() is None:
        return False
    if challenge.expires_at.tzinfo is None or challenge.expires_at.utcoffset() is None:
        return False
    if challenge.expires_at <= current.astimezone(timezone.utc):
        return False
    if challenge.record_name != f"_ai-command-center-challenge.{challenge.domain}":
        return False
    if not isinstance(observed_txt_records, (list, tuple, set, frozenset)):
        return False

    for raw_record in observed_txt_records:
        if not isinstance(raw_record, str):
            continue
        candidate = raw_record.strip().strip('"')
        candidate_hash = hashlib.sha256(candidate.encode("utf-8")).hexdigest()
        if hmac.compare_digest(candidate_hash, challenge.token_hash):
            return True
    return False


@dataclass(frozen=True)
class AuthorizationEvidence:
    relationship: str
    user_attested: bool
    verified_domains: tuple[str, ...] = ()
    written_permission_reference: str | None = None
    written_permission_assets: tuple[ScopeAsset, ...] = ()
    organization_admin_approved_assets: tuple[ScopeAsset, ...] = ()
    reviewed_by_human: bool = False
    revoked: bool = False
    expires_at: datetime | None = None


def _normalized_evidence_asset_keys(
    raw_assets: Iterable[ScopeAsset],
    evidence_label: str,
    reasons: list[str],
) -> set[tuple[str, str]]:
    if not isinstance(raw_assets, (tuple, list, set, frozenset)):
        reasons.append(f"{evidence_label} must list exact assets.")
        return set()
    keys = set()
    for raw_asset in raw_assets:
        if not isinstance(raw_asset, ScopeAsset):
            reasons.append(f"{evidence_label} contains an invalid asset record.")
            continue
        try:
            normalized = raw_asset.normalized()
        except ScopeValidationError:
            reasons.append(f"{evidence_label} contains an invalid asset identifier.")
            continue
        keys.add((normalized.asset_type, normalized.identifier))
    return keys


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
    """Evaluate exact per-asset evidence; never grants active-testing permission."""
    normalized, _methods = validate_scope(assets, requested_methods)
    reasons: list[str] = []
    relationship = str(evidence.relationship or "").strip().lower()

    if evidence.revoked is True:
        return AuthorizationDecision("REVOKED", ("Authorization has been revoked.",), normalized, False)
    if not isinstance(evidence.revoked, bool):
        reasons.append("Revocation state must be a verified boolean value.")
    if relationship not in RELATIONSHIPS:
        reasons.append("The user's relationship to the asset is not specified.")
    if evidence.user_attested is not True:
        reasons.append("The user must explicitly attest that they are authorized to request this review.")
    if evidence.user_attested not in (True, False) or not isinstance(evidence.user_attested, bool):
        reasons.append("User attestation must be a verified boolean value.")

    current = now or datetime.now(timezone.utc)
    current_is_aware = (
        isinstance(current, datetime)
        and current.tzinfo is not None
        and current.utcoffset() is not None
    )
    if not current_is_aware:
        reasons.append("Authorization evaluation time must be a timezone-aware datetime.")
    if evidence.expires_at is not None:
        expiry = evidence.expires_at
        if not isinstance(expiry, datetime):
            reasons.append("Authorization expiry must be a timezone-aware datetime.")
        elif expiry.tzinfo is None or expiry.utcoffset() is None:
            reasons.append("Authorization expiry must include a timezone.")
        elif current_is_aware and expiry <= current:
            return AuthorizationDecision("EXPIRED", ("Authorization evidence has expired.",), normalized, False)

    verified_domains: set[str] = set()
    if not isinstance(evidence.verified_domains, (tuple, list, set, frozenset)):
        reasons.append("Verified domains must be listed individually.")
    else:
        for raw_domain in evidence.verified_domains:
            try:
                verified_domains.add(ScopeAsset("domain", raw_domain).normalized().identifier)
            except ScopeValidationError:
                reasons.append("Domain verification evidence contains an invalid domain.")

    permission_keys = _normalized_evidence_asset_keys(
        evidence.written_permission_assets, "Written permission evidence", reasons
    )
    admin_approved_keys = _normalized_evidence_asset_keys(
        evidence.organization_admin_approved_assets, "Organization-admin approval", reasons
    )
    has_written_reference = bool(str(evidence.written_permission_reference or "").strip())

    if relationship == "owner":
        for asset in normalized:
            key = (asset.asset_type, asset.identifier)
            if asset.asset_type == "domain":
                if asset.identifier not in verified_domains:
                    reasons.append(
                        f"Domain control has not been verified for this exact asset: {asset.identifier}. Use DNS TXT or an HTTP challenge."
                    )
            elif not (has_written_reference and key in permission_keys):
                reasons.append(
                    f"Written permission must explicitly cover this exact {asset.asset_type.replace('_', ' ')} asset: {asset.identifier}."
                )

    elif relationship == "company_authorized":
        if not has_written_reference and not admin_approved_keys:
            reasons.append("Company authorization or approval by an organization administrator is required.")
        for asset in normalized:
            key = (asset.asset_type, asset.identifier)
            covered_by_written_permission = has_written_reference and key in permission_keys
            covered_by_admin_approval = key in admin_approved_keys
            if not (covered_by_written_permission or covered_by_admin_approval):
                reasons.append(
                    f"Company permission or administrator approval must explicitly cover this exact asset: {asset.identifier}."
                )

    elif relationship == "third_party":
        if not has_written_reference:
            reasons.append("Written permission from the asset owner is required.")
        for asset in normalized:
            key = (asset.asset_type, asset.identifier)
            if not (has_written_reference and key in permission_keys):
                reasons.append(
                    f"Written owner permission must explicitly cover this exact asset: {asset.identifier}."
                )

    else:
        reasons.append("A recognized authorization relationship is required.")

    if evidence.reviewed_by_human is not True:
        reasons.append("Human scope and authorization review is pending.")
    if evidence.reviewed_by_human not in (True, False) or not isinstance(evidence.reviewed_by_human, bool):
        reasons.append("Human-review state must be a verified boolean value.")

    if reasons:
        status = "PENDING_EVIDENCE" if evidence.reviewed_by_human is not True else "REVIEW_REQUIRED"
        return AuthorizationDecision(status, tuple(dict.fromkeys(reasons)), normalized, False)

    return AuthorizationDecision(
        "READY_FOR_PASSIVE_REVIEW",
        ("Evidence covers every exact asset and passed human review; this is not legal certification or approval for active testing.",),
        normalized, True, False,
    )


def active_testing_is_available() -> bool:
    """The current Pentester workflow is permanently passive-only."""
    return False
