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
- First-party Georgian customer dashboard served from the FastAPI application at `/`, with same-origin static assets, restrictive Content Security Policy, and no third-party scripts/CDNs.
- Basic browser registration/login, organization create/select, task submission, status polling, and completed-result viewing. Session tokens remain in memory only and are not persisted across page reloads.
- Supabase Auth API proxy for registration, password login, refresh, and logout.
- Supabase Auth email confirmation and password recovery: signup/recovery email callbacks exchange one-time token hashes, and password updates require a verified bearer session. The callback URL is fixed to `AUTH_REDIRECT_URL`; signup/recovery responses do not disclose account existence.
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
- PostgreSQL migration `0004_organization_task_intake.sql`: tenant-scoped task submissions with RLS; customers can create/list tasks but cannot update or delete them.
- PostgreSQL migration `0005_durable_organization_task_queue.sql`: atomic `FOR UPDATE SKIP LOCKED` claims, bounded leases, retry counters/scheduling, stale-claim rejection, and service-role-only completion RPCs. Customer JWTs cannot read worker result JSON or queue coordination fields.
- PostgreSQL migration `0006_tenant_task_result_reads.sql`: grants tenant members read access to completed result JSON and safe error codes only through the existing organization-membership RLS policy; worker claim tokens and lease metadata remain private.
- PostgreSQL migration `0007_renew_organization_task_lease.sql`: lets the trusted worker renew an unexpired lease only with its current claim token; stale or completed claims cannot be revived.
- PostgreSQL migration `0008_idempotent_organization_task_intake.sql`: creates tasks through a membership-checked RPC, enforces a unique idempotency key per organization and creator, returns the original task for an identical retry, rejects key reuse with different content, and removes direct authenticated INSERT access.
- PostgreSQL migration `0009_cancel_pending_organization_tasks.sql`: allows a task creator or organization admin to cancel `submitted`/`queued` work under a row lock; a task already `running` cannot be cancelled until cooperative worker cancellation is implemented.
- Authenticated `POST /v1/organizations/{organization_id}/tasks` requires an `Idempotency-Key`; retries with the same key and payload return the original task. `GET /v1/organizations/{organization_id}/tasks` lists tenant-visible tasks.
- Authenticated `DELETE /v1/organizations/{organization_id}/tasks/{task_id}` allows the task creator or an organization admin to cancel work that has not yet been claimed; active work returns a conflict.
- Authenticated `GET /v1/organizations/{organization_id}/tasks/{task_id}/result`: returns a task result only when PostgreSQL RLS confirms membership in the task's organization; unknown or cross-tenant tasks both return 404.
- Independent `worker.py` process: polls the queue with a server-only service-role credential, runs Director/department orchestration without local JSON persistence, honors customer-selected departments, stores bounded results, and records safe retryable failures.
- PostgreSQL migration `0010_tenant_ai_usage_metering.sql` records provider-reported prompt/completion token counts per task in an idempotent, tenant-isolated ledger. The trusted worker persists usage before task completion; authenticated organization members can read aggregated usage through `GET /v1/organizations/{organization_id}/tasks/usage`.
- PostgreSQL migration `0011_versioned_ai_model_pricing.sql` snapshots an estimated USD token cost per provider call using effective-dated published input/output prices; this is not a provider invoice and excludes taxes, discounts, cache-storage charges, and non-token services. The current price book includes Groq GPT-OSS 120B and Gemini 3.8 Flash; unknown models remain explicitly unpriced. Existing usage events retain their cost snapshot when future price versions are added.
- PostgreSQL migration `0012_subscription_plans_and_task_quotas.sql` assigns each organization a Free subscription, exposes tenant-visible plan entitlements, and enforces monthly task and concurrent-task limits inside the idempotent task-creation transaction. Paid plan catalog prices are provisional and marked unavailable for purchase until billing checkout/webhooks are deployed.
- PostgreSQL migration `0014_monthly_ai_cost_budget_guard.sql` adds internal estimated AI-cost thresholds per plan (Free $1, Starter $5, Pro $20, Business $60 per billing period). Task admission is serialized with usage writes; new tasks are paused after the threshold is reached or if a model has no verified price. The dashboard displays the estimated spend and remaining threshold.
- PostgreSQL migration `0013_stripe_subscription_webhooks.sql` stores verified Stripe event IDs, hashes and timestamps, and synchronizes paid subscriptions through a service-role-only RPC. Duplicate and out-of-order events cannot overwrite newer subscription state.
- SaaS worker execution explicitly disables access to the shared local Technical workspace. Tenant file access remains unavailable until private tenant-scoped object storage/workspaces are implemented.
- PostgreSQL CI integration tests cover cross-tenant visibility, owner-only
  role changes, administrator restrictions, owner protection, and direct-write
  denial.
- Readiness remains HTTP 503 until production database, queue, and deployment
  configuration are complete.

## Container deployment scaffold

The repository includes a non-root Python image and a three-service Compose
configuration: customer API, durable worker, and isolated Stripe webhook
receiver. The API container receives only the Supabase publishable key and
Stripe Checkout configuration. The worker and webhook receiver receive the
service-role credential; only the worker receives operator-side AI provider
keys, and only the webhook receiver receives the Stripe webhook signing secret.
All three containers use read-only root filesystems, drop Linux capabilities,
and enable `no-new-privileges`. API and webhook ports bind to localhost by
default so a TLS reverse proxy can sit in front of them.

For a local integration smoke test:

```bash
cp .env.example .env
# Edit .env with your Supabase project URL, publishable key, worker-only
# service-role key, and the AI provider key(s) you intend to use.
docker compose up --build -d
docker compose logs -f api worker billing-webhook
```

The browser UI is available at `http://127.0.0.1:8000` on the host. For any
public environment, configure HTTPS at a reverse proxy, authentication rate
limits, CAPTCHA/abuse controls, secret management/rotation, monitoring,
backups, and restore drills before accepting customers. This Compose file is
a deployment scaffold, not a production-readiness certification. Never copy
`SUPABASE_SERVICE_ROLE_KEY` into the API service or frontend.

### Nginx TLS and rate-limit template

A starting reverse-proxy configuration is provided at
`deploy/nginx/ai-command-center.conf`. Include it from the Nginx `http {}`
context after replacing the domain and certificate paths. It routes the
customer API to localhost port 8000 and the signed Stripe webhook endpoint to
the isolated receiver on localhost port 8001. It applies separate per-IP
limits to login, registration, password recovery, token verification,
refresh, password changes, task creation, and general API traffic; rejected
requests receive HTTP 429.

The access-log format records the request path without its query string so
one-time `token_hash` values from signup/recovery links are not written to the
normal access log. Keep query strings out of proxy/CDN logs as well. The
template is a baseline, not a substitute for CAPTCHA, bot/abuse monitoring,
account-level controls, or security review. Limits are keyed by the address
Nginx sees; if a CDN/load balancer is in front, configure the real-IP module
only with that provider's trusted published CIDRs. Never trust arbitrary
client-supplied `X-Forwarded-For` values. Validate the final config with
`nginx -t` before reload and test the 429 behavior from an external client.


## Stripe billing setup

The repository now contains owner-authorized Checkout and Billing Portal endpoints,
plus a separate billing-webhook container. The customer API never receives the
Supabase service-role key. Only the worker and isolated webhook process receive it.

Before enabling paid plans:

1. Create recurring monthly USD prices in Stripe that match the plan catalog
   ($19 Starter, $49 Pro, $149 Business), then copy their price_... IDs.
2. Set STRIPE_SECRET_KEY, STRIPE_PRICE_STARTER, STRIPE_PRICE_PRO,
   STRIPE_PRICE_BUSINESS, BILLING_SUCCESS_URL, and BILLING_CANCEL_URL.
3. Set STRIPE_WEBHOOK_SECRET in the webhook service only. Configure Stripe to
   send checkout.session.completed, customer.subscription.created,
   customer.subscription.updated, customer.subscription.deleted,
   invoice.paid, and invoice.payment_failed to
   https://YOUR_DOMAIN/v1/billing/stripe/webhook.
4. Configure the reverse proxy to route that webhook path to the internal
   127.0.0.1:8001 service. Compose binds this port to localhost only; do not expose it directly to the public internet.
5. Verify a complete test-mode checkout, subscription update, payment failure,
   cancellation, and duplicate/out-of-order webhook delivery. Only then set
   BILLING_WEBHOOK_ENABLED=true in the customer API and sales_enabled=true for
   the paid rows in ai_subscription_plans.

Paid plans remain unavailable for purchase by default. A verified Stripe
webhook maps configured Price IDs to plan codes and applies subscription changes
through a service-role-only, idempotent database RPC. Duplicate event IDs with
different payload hashes are rejected. Live Stripe account configuration and
production payment verification have not been performed by CI.

## Supabase Auth email configuration

Set `AUTH_REDIRECT_URL` to the exact HTTPS callback URL for the customer
dashboard, for example `https://app.example.com/auth/confirm`. Add that exact
URL to the Supabase project's Auth redirect allow list. For local-only
development, `http://127.0.0.1:8000/auth/confirm` is accepted; non-loopback
HTTP redirects are rejected.

In Supabase Dashboard → Authentication → Email Templates, configure the
confirmation and password-recovery templates to send the one-time token hash
to the same callback:

**Confirm signup**
```html
<h2>Confirm your email address</h2>
<p>Follow this link to finish creating your account:</p>
<a href="{{ .RedirectTo }}?token_hash={{ .TokenHash }}&type=signup">Confirm email</a>
```

**Reset password**
```html
<h2>Reset your password</h2>
<p>Follow this link to choose a new password:</p>
<a href="{{ .RedirectTo }}?token_hash={{ .TokenHash }}&type=recovery">Reset password</a>
```

The callback accepts only `signup` and `recovery` token types, removes the
one-time token from the browser address bar before exchange, and never trusts
a user-supplied next/redirect path. Configure and verify SMTP delivery,
confirmation, expired-link handling, and password reset in the actual Supabase
project before public launch.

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

- Production Supabase Auth project configuration, signup/recovery email templates, verified SMTP delivery, and end-to-end email callback testing.
- Invitations, invitation email delivery, organization administration UI,
  and owner transfer.
- Application-level rate limiting, abuse monitoring, and CAPTCHA policy for
  public auth endpoints; configure these before public exposure.
- Production worker deployment, service-role secret provisioning/rotation, cooperative cancellation for running tasks, worker scaling, operational alerts, and end-to-end concurrency/load testing.
- Private tenant-scoped object storage/workspaces, upload validation, retention, and production persistence for customer files.
- Live DNS resolution, persistent DNS challenges, and Pentester customer flow.
- Telegram, WhatsApp, and email delivery.
- Live Stripe account/product/price configuration and production webhook/payment verification; paid plans remain disabled until those checks pass.
- Hard per-call cost reservations and cooperative cancellation of already-running work at the AI budget threshold; the current budget guard is an admission threshold, not a strict spend cap.
- Production deployment, monitoring, backup/restore drills, and incident response.

## Release gates

A public beta must not open until all of the following pass:

1. Supabase Auth project and signing-key configuration, signup confirmation and password recovery templates, SMTP delivery, and complete email callback flows are configured and verified.
2. Public auth endpoints have rate limits, abuse monitoring, and CAPTCHA
   controls configured and tested.
3. Every tenant-owned table has explicit grants and RLS policies, with
   cross-tenant denial tests.
4. Database migrations, backups, restore drills, and retention policies exist.
5. Queue retry behavior, idempotency, and cancellation of unclaimed tasks are tested; cooperative cancellation of running work and scheduler recovery still require validation.
6. Secret handling, rate limits, abuse controls, and audit logs are reviewed.
7. Pentester asset verification and exact-scope approval are enforced server-side.
8. Monthly task/concurrent-task quotas and estimated AI-budget admission thresholds are enforced server-side; hard per-call spending caps, Stripe test-mode/live payment verification, and paid-plan activation remain release gates.
9. End-to-end tests cover signup through task completion and notifications.
10. Deployment, monitoring, incident response, and privacy/legal materials are ready.

A green CI workflow is necessary but does not prove live AI outputs are
factually correct or that a production Supabase project is configured.
