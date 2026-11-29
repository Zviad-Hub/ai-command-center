# SaaS architecture and release gates

## Product direction

The commercial product is a multi-tenant browser application. Customers use one
account and one subscription; provider credentials remain operator-managed and
are never requested from customers. The AI Director coordinates the seven
existing departments (Media, Tenders, Finance, Business, Pentester, Technical,
and Audit).

## Target service topology

1. Responsive web client.
2. FastAPI gateway with **Supabase Auth** as the initial managed identity
   provider. The API validates bearer tokens with the Auth server; customers do
   not provide model-provider credentials.
3. Supabase PostgreSQL with tenant membership and Row Level Security (RLS).
   Customer-facing database access must run under the customer's verified JWT
   so RLS applies; privileged service credentials are restricted to isolated
   worker operations and never sent to the browser.
4. AI Director and department orchestration layer.
5. Durable task queue and scheduler with retries, idempotency, and dead-letter
   handling.
6. Object storage for private customer documents.
7. Model gateway with operator-side provider secrets, fallback policy, token and
   cost metering, and per-tenant quotas.
8. Notification adapters for email, Telegram, and WhatsApp Business Platform.
9. Billing, subscription entitlements, observability, and support tooling.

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
- Supabase Auth bearer-token verification against the configured Auth `/user`
  endpoint; invalid tokens return 401 and provider outages fail closed with 503.
- A minimal authenticated `GET /v1/me` endpoint returns only the verified user ID.
- Liveness endpoint (`GET /health/live`).
- Readiness endpoint (`GET /health/ready`) that intentionally returns HTTP 503
  until authentication, tenant isolation, persistence, and queue integration
  are implemented.
- API documentation endpoints are disabled by default.
- Conservative response headers are applied to API responses (no-sniff, frame denial, no-referrer, no-store, restrictive CSP, same-origin resource policy).
- Automated tests for these safety properties.

### Local smoke test

Copy `.env.example` to `.env` and set `SUPABASE_URL` plus the project's
`SUPABASE_PUBLISHABLE_KEY` to exercise `/v1/me`. The publishable key is not a
service-role credential; never put a Supabase secret/service-role key in the
browser or expose it to customers. Keep real `.env` values out of Git.

Install the repository requirements, then start the API from the repository root:

```bash
uvicorn api.app:app --env-file .env --host 127.0.0.1 --port 8000
```

Check `http://127.0.0.1:8000/health/live` for process liveness. The readiness
endpoint intentionally returns HTTP 503 until the missing production controls
are implemented. Do not expose this development server to the public internet.

### Not implemented yet (do not advertise as available)

- Customer registration/login UI, password reset, or a configured Supabase project.
- Tenant membership, roles, tenant-isolated database/RLS migrations, or billing.
- Customer task submission API or browser UI.
- Durable scheduler, worker queue, PostgreSQL, Redis, and object storage.
- Live DNS resolution, persistent DNS challenges, or Pentester customer flow.
- Telegram, WhatsApp, email delivery, or production deployment.

## Release gates

A public beta must not be opened until all of the following pass:

1. Supabase Auth project, asymmetric signing keys, account recovery, and email
   delivery are configured and verified.
2. Tenant isolation has automated cross-tenant denial tests against PostgreSQL
   RLS; all tenant-owned tables have explicit grants and policies.
3. Database migrations, backups, restore drills, and retention policies exist.
4. Queue retries, idempotency, cancellation, and scheduler recovery are tested.
5. Secret handling, rate limits, abuse controls, and audit logs are reviewed.
6. Pentester asset verification and exact-scope approval are server-side.
7. Usage/cost metering and per-plan limits are enforced server-side.
8. End-to-end tests cover signup through task completion and notifications.
9. Deployment, monitoring, incident response, and privacy/legal materials are ready.

A green unit-test workflow is necessary but does not by itself satisfy these
release gates or prove that live AI outputs are factually correct.


## Tenant identity schema (migration foundation)

The first Supabase PostgreSQL migration is in
`supabase/migrations/0001_tenant_core.sql`. It creates organizations and
organization memberships, enables RLS on both tables, and grants authenticated
clients read-only access. Organization creation is an atomic, authenticated
database function: the owner identity is taken from `auth.uid()`, never from a
browser-supplied user ID.

Membership and role writes are deliberately not exposed to clients yet. There
is no invitation flow, role-management endpoint, task API, or tenant data
surface in this migration. The Python migration-contract tests check that the
expected RLS/grant/function safeguards remain present; they are not a substitute
for running the migration against a real Supabase PostgreSQL project and
performing cross-tenant integration tests. Do not enable customer traffic until
those database-level tests pass.
