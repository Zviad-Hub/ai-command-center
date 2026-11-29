# SaaS architecture and release gates

## Product direction

The commercial product is a multi-tenant browser application. Customers use one
account and one subscription; provider credentials remain operator-managed and
are never requested from customers. The AI Director coordinates seven
departments: Media, Tenders, Finance, Business, Pentester, Technical, and Audit.

## Target service topology

1. Responsive web client.
2. FastAPI gateway with Supabase Auth as the managed identity provider.
3. Supabase PostgreSQL with tenant membership and Row Level Security (RLS).
   Customer-facing database requests carry the verified customer's JWT so RLS
   applies. Service-role credentials must never reach a browser or customer.
4. AI Director and department orchestration layer.
5. Durable task queue and scheduler with retries, idempotency, and dead-letter
   handling.
6. Private object storage for customer documents.
7. Model gateway with operator-side provider secrets, fallback policy, token
   and cost metering, and per-tenant quotas.
8. Email, Telegram, and WhatsApp Business Platform notification adapters.
9. Billing, subscription entitlements, observability, and support tooling.

## Security boundaries

- Never accept a tenant ID from a browser as proof of membership.
- Authentication and authorization must precede task submission or queueing.
- Customer-facing database access uses the caller's JWT and RLS.
- Provider keys remain in server-side secret management.
- Private uploads require short-lived signed access and content validation.
- Consequential actions require explicit human approval and audit logs.
- Pentester remains passive-only. DNS TXT proves control of that exact DNS
  zone, not legal authority over unrelated infrastructure. No active scanning
  or target connections are enabled by this foundation.

## Implemented foundation

- FastAPI application with docs endpoints disabled by default.
- Supabase Auth API proxy for registration, password login, refresh, and logout.
- Supabase Auth bearer-token verification; invalid tokens return 401 and
  provider outages fail closed with 503.
- Sanitized validation errors prevent submitted passwords and refresh tokens
  from being echoed in API error responses.
- PostgreSQL migration `0001_tenant_core.sql`: organizations and memberships,
  RLS policies, read-only client grants, and atomic owner creation from
  `auth.uid()`.
- PostgreSQL migration `0002_organization_api_rpc.sql`: authenticated
  organization creation through a SECURITY INVOKER public RPC.
- PostgreSQL migration `0003_organization_member_management.sql`: role
  changes and member removal through narrow, server-authorized RPCs.
- Authenticated `GET /v1/organizations` and `POST /v1/organizations`.
- Authenticated `GET /v1/organizations/{organization_id}/members`, protected
  by RLS; only the member themself or organization admins can see membership.
- Authenticated `PATCH /v1/organizations/{organization_id}/members/{user_id}/role`:
  only the organization owner can promote/demote members; owner role is immutable
  through this endpoint.
- Authenticated `DELETE /v1/organizations/{organization_id}/members/{user_id}`:
  owners may remove admins/members; admins may remove members only; nobody can
  remove the owner or themselves through this endpoint.
- PostgreSQL CI integration tests cover cross-tenant visibility, owner-only
  role changes, administrator restrictions, owner protection, and direct-write
  denial.
- Readiness remains HTTP 503 until production database, queue, and deployment
  configuration are complete.

## Configuration and local smoke test

Set `SUPABASE_URL` and `SUPABASE_PUBLISHABLE_KEY` in the API environment. Run the worker separately with `SUPABASE_URL` and `SUPABASE_SERVICE_ROLE_KEY`; the service-role secret must exist only in the worker's secret store, never in the API's public configuration or browser bundle. Start it with `python worker.py` (or `python worker.py --once` for a one-task smoke run).
Never commit real values or expose a service-role key to customers.

Run from the repository root:

```bash
uvicorn api.app:app --host 127.0.0.1 --port 8000
```

Test the authentication endpoints, `GET /v1/me`, organization endpoints, and
membership endpoints using a configured Supabase project. Do not expose this
development server publicly.

## Not implemented yet — do not advertise as available

- Customer registration/login UI, password reset UI, production Supabase
  configuration, and verified email delivery.
- Invitations, invitation email delivery, organization administration UI,
  and owner transfer.
- Application-level rate limiting, abuse monitoring, and CAPTCHA policy for
  public auth endpoints; configure these before public exposure.
- Customer task submission API or browser UI.
- Durable scheduler, worker queue, Redis, private object storage, and
  production persistence for agent tasks.
- Live DNS resolution, persistent DNS challenges, and Pentester customer flow.
- Telegram, WhatsApp, and email delivery.
- Billing, usage/cost metering, quotas, production deployment, monitoring,
  backup/restore drills, and incident response.

## Release gates

A public beta must not open until all of the following pass:

1. Supabase Auth project, signing-key configuration, account recovery, and
   email delivery are configured and verified.
2. Public auth endpoints have rate limits, abuse monitoring, and CAPTCHA
   controls configured and tested.
3. Every tenant-owned table has explicit grants and RLS policies, with
   cross-tenant denial tests.
4. Database migrations, backups, restore drills, and retention policies exist.
5. Queue retries, idempotency, cancellation, and scheduler recovery are tested.
6. Secret handling, rate limits, abuse controls, and audit logs are reviewed.
7. Pentester asset verification and exact-scope approval are enforced server-side.
8. Usage/cost metering and per-plan limits are enforced server-side.
9. End-to-end tests cover signup through task completion and notifications.
10. Deployment, monitoring, incident response, and privacy/legal materials are ready.

A green CI workflow is necessary but does not prove live AI outputs are
factually correct or that a production Supabase project is configured.
