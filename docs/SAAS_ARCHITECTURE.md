# SaaS architecture and release gates

## Product direction

The commercial product is a multi-tenant browser application. Customers use one
account and one subscription; provider credentials remain operator-managed and
are never requested from customers. The AI Director coordinates the seven
existing departments (Media, Tenders, Finance, Business, Pentester, Technical,
and Audit).

## Target service topology

1. Responsive web client.
2. API gateway with managed authentication, tenant membership, role-based
   permissions, rate limits, and request validation.
3. AI Director and department orchestration layer.
4. Durable task queue and scheduler with retries, idempotency, and dead-letter
   handling.
5. PostgreSQL for tenant-scoped users, tasks, preferences, usage, audit events,
   and authorization evidence; object storage for private customer documents.
6. Model gateway with operator-side provider secrets, fallback policy, token and
   cost metering, and per-tenant quotas.
7. Notification adapters for email, Telegram, and WhatsApp Business Platform.
8. Billing, subscription entitlements, observability, and support tooling.

## Non-negotiable security boundaries

- Every customer-owned record is tenant-scoped on the server. Never accept a
  tenant ID from a browser as proof of membership.
- Authentication and authorization are enforced before any task is queued.
- Database access uses tenant-aware queries and, where supported, row-level
  security as defense in depth.
- Provider keys are stored only in server-side secret management.
- Private uploads use signed, short-lived access and malware/content validation.
- Consequential actions remain behind explicit human approval and audit logs.
- Pentester remains passive-only. DNS TXT verification proves DNS control for
  that exact domain, not legal authority over unrelated infrastructure. No
  active scanning or target connections are enabled by this foundation.

## Implementation status

### Foundation added in this change

- FastAPI application entry point.
- Liveness endpoint (`GET /health/live`).
- Readiness endpoint (`GET /health/ready`) that intentionally returns HTTP 503
  until authentication, tenant isolation, persistence, and queue integration
  are implemented.
- API documentation endpoints are disabled by default.
- Conservative response headers are applied to API responses (no-sniff, frame denial, no-referrer, no-store, restrictive CSP, same-origin resource policy).
- Automated tests for these safety properties.

### Local smoke test

Install the repository requirements, then start the API from the repository root:

```bash
uvicorn api.app:app --host 127.0.0.1 --port 8000
```

Check `http://127.0.0.1:8000/health/live` for process liveness. The readiness
endpoint intentionally returns HTTP 503 until the missing production controls
are implemented. Do not expose this development server to the public internet.

### Not implemented yet (do not advertise as available)

- Customer registration, login, password reset, or managed identity provider.
- Tenant membership, roles, tenant-isolated database, or billing.
- Customer task submission API or browser UI.
- Durable scheduler, worker queue, PostgreSQL, Redis, and object storage.
- Live DNS resolution, persistent DNS challenges, or Pentester customer flow.
- Telegram, WhatsApp, email delivery, or production deployment.

## Release gates

A public beta must not be opened until all of the following pass:

1. Managed authentication and account recovery are configured.
2. Tenant isolation has automated cross-tenant denial tests.
3. Database migrations, backups, restore drills, and retention policies exist.
4. Queue retries, idempotency, cancellation, and scheduler recovery are tested.
5. Secret handling, rate limits, abuse controls, and audit logs are reviewed.
6. Pentester asset verification and exact-scope approval are server-side.
7. Usage/cost metering and per-plan limits are enforced server-side.
8. End-to-end tests cover signup through task completion and notifications.
9. Deployment, monitoring, incident response, and privacy/legal materials are ready.

A green unit-test workflow is necessary but does not by itself satisfy these
release gates or prove that live AI outputs are factually correct.
