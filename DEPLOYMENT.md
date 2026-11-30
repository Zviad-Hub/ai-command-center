# AI Command Center — Deployment Guide

This guide deploys the first hosted version using Render + Supabase.

## What gets created

- **API web service** — serves the Georgian dashboard and authenticated API.
- **Background worker** — claims queued tasks from Supabase and runs the AI departments.
- **Supabase** — authentication, PostgreSQL, row-level security, durable task queue and usage ledger.

Stripe is intentionally not deployed yet. The application keeps billing disabled (BILLING_WEBHOOK_ENABLED=false) until subscription checkout and webhook handling are ready. The optional AI semantic-audit pass is also disabled initially to avoid one extra provider request per task.

## Expected starting infrastructure cost

The Blueprint uses Render's legacy starter compute plan for both the web service and background worker. Render currently lists this tier at **$7/month per service**, so the two-service baseline is approximately **$14/month**. The Render Hobby workspace plan is $0/month. This excludes Supabase plan charges, AI provider usage, Tavily usage, taxes, and any additional bandwidth/build usage. Check the live Render checkout before confirming anything.

Both services are kept on paid always-on compute deliberately: the worker is a persistent queue consumer and must not sleep while tasks are waiting. The API is also kept always-on for a predictable customer experience. Do not change the worker to a free web service; Render Free web services sleep after 15 minutes of inactivity and are not a production worker option.

## 1. Create the Supabase project

1. Create a Supabase project in a region close to Frankfurt if available.
2. Save the project URL and the **publishable** API key.
3. In **Project Settings → API Keys**, copy the publishable key for the API service.
4. Copy the **service_role** key separately for the worker only. Treat it as a root secret. Never put it in the browser, the API service, GitHub source code, or chat.

## 2. Apply the database migrations

Open the repository folder supabase/migrations. Apply every SQL migration in numeric order, from 0001_tenant_core.sql through 0014_monthly_ai_cost_budget_guard.sql, to the Supabase project's SQL Editor. Run one migration at a time and wait for success before moving to the next. Do not skip or reorder migrations.

The repository's CI workflow applies this same ordered migration set to PostgreSQL and runs tenant-isolation, queue, usage-metering, subscription, and budget-guard SQL tests. CI passing is not a substitute for applying the migrations to the actual Supabase project.

## 3. Configure Supabase Auth

In **Authentication → URL Configuration**:

- Set the Site URL to https://ai-command-center-api.onrender.com.
- Add https://ai-command-center-api.onrender.com/auth/confirm to the Redirect URLs allowlist.

If Render assigns a different service hostname, replace both URLs with the actual API hostname. The exact same confirmation URL must be supplied to Render as AUTH_REDIRECT_URL.

Email confirmation should remain enabled for public registration. Before inviting real customers, configure a production SMTP provider and test signup, confirmation, login, logout, and password recovery end to end.

## 4. Deploy the Render Blueprint

1. In Render, choose **New → Blueprint**.
2. Connect the GitHub repository Zviad-Hub/ai-command-center and select branch main (or the reviewed deployment branch if instructed).
3. Review the two services. Do not add the Stripe webhook service at this stage.
4. Enter the environment values when Render requests them:

### API service: ai-command-center-api

- SUPABASE_URL — Supabase project URL.
- SUPABASE_PUBLISHABLE_KEY — Supabase publishable key.
- AUTH_REDIRECT_URL — https://ai-command-center-api.onrender.com/auth/confirm (replace hostname if Render assigns another one).

### Worker service: ai-command-center-worker

- SUPABASE_URL — same Supabase project URL.
- SUPABASE_SERVICE_ROLE_KEY — Supabase service_role key.
- GROQ_API_KEY — Groq API key used by the AI provider.
- TAVILY_API_KEY — optional; leave blank initially if you do not have a Tavily key. Add it later to enable research features.

Never paste any of these values into GitHub files, issue comments, screenshots, or ChatGPT. Enter them only in the matching Render environment-variable fields. Do not reuse the service_role key in the API service.

5. Confirm the total monthly price shown by Render before clicking **Deploy**. Cancel if the amount or services differ from this guide.
6. Wait for both services to finish deploying.

## 5. Verify the deployment

Open:

- https://ai-command-center-api.onrender.com/health/live — should return {"status":"alive"}.
- https://ai-command-center-api.onrender.com/ — should show the Georgian dashboard.
- https://ai-command-center-api.onrender.com/health/ready — currently returns HTTP 503 intentionally. It is a production-readiness gate, not the liveness check. Do not treat a 503 here as a successful production-readiness result.

Then test with a newly created account:

1. Register and confirm the email.
2. Log in.
3. Create an organization.
4. Submit one low-cost test task.
5. Confirm it moves from submitted/queued to running and then completed.
6. Open the result and inspect the department output.
7. Confirm usage events are recorded.

Do not invite paying customers until the live Supabase migrations, RLS behavior, email flow, worker execution, usage metering, and failure/retry behavior have been verified on the deployed environment.

## 6. Billing launch (later)

Stripe is deliberately excluded from the initial Blueprint because billing is disabled in the application. Before launch, configure Stripe products/prices and webhook secrets, test subscription lifecycle events, then add the separate webhook service and set BILLING_WEBHOOK_ENABLED=true only after the full flow passes.

## Current limitations

- The app is under active development; some department workflows are advisory-only.
- Pentester is passive analysis only; it does not scan or probe systems.
- The technical department does not autonomously edit or deploy source code.
- Live AI output quality tests require valid provider credentials and consume provider quota.
- A green GitHub CI run does not prove that the live hosted environment is production-ready.
