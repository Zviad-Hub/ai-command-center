# Free preview deployment

This setup is intended for a no-card functional preview, not paying customers or production traffic.

## What runs where

- **Render Free web service:** serves the Georgian dashboard and authenticated FastAPI endpoints.
- **Supabase:** authentication, PostgreSQL, row-level security and durable task queue.
- **GitHub Actions:** checks the queue every five minutes and processes at most one task per run with `python worker.py --once`.
- **Stripe:** not deployed; billing remains disabled.

The repository is public, so do not submit confidential customer data or real customer secrets in task descriptions. Keep all provider keys and the Supabase service-role key in secret stores only.

## 1. Create and configure Supabase

1. Create a Supabase project on its Free plan.
2. Copy the project URL and publishable key for the API.
3. Copy the service-role key separately for GitHub Actions only.
4. Apply the 14 SQL migrations in `supabase/migrations` in numeric order: `0001_tenant_core.sql` through `0014_monthly_ai_cost_budget_guard.sql`.
5. In Supabase Authentication → URL Configuration, set the Site URL to the Render API URL and add `https://YOUR-RENDER-HOSTNAME.onrender.com/auth/confirm` to Redirect URLs.
6. Configure the signup and recovery email templates as described in `docs/SAAS_ARCHITECTURE.md`. For real users, configure SMTP and test email delivery first.

Never put the service-role key in Render's API environment, browser code, GitHub files, issues, or chat.

## 2. Deploy the Render API

1. Open Render → New → Blueprint.
2. Connect `Zviad-Hub/ai-command-center`.
3. Select branch `main` (the free-preview changes have already been merged).
4. Review the Blueprint: it must show exactly one service, `ai-command-center-api`, with the **Free** plan.
5. Add these API environment values when prompted:
   - `SUPABASE_URL`: Supabase project URL.
   - `SUPABASE_PUBLISHABLE_KEY`: Supabase publishable key.
   - `AUTH_REDIRECT_URL`: the exact Render URL ending in `/auth/confirm`.
6. Confirm the service plan says Free and the amount due now is $0 before creating it. Cancel if Render asks you to select paid compute.

The Free web service can sleep after 15 minutes without inbound traffic and may take about a minute to wake. Its filesystem is ephemeral. The app stores durable customer/task data in Supabase, not on the Render filesystem.

## 3. Add GitHub Actions secrets

In the public GitHub repository open Settings → Secrets and variables → Actions → New repository secret. Add:

Required:
- `SUPABASE_URL`
- `SUPABASE_SERVICE_ROLE_KEY`
- `GROQ_API_KEY`

Optional:
- `TAVILY_API_KEY` (leave it absent if you do not use research features).

The workflow runs on a five-minute schedule and can also be started manually from Actions → Free Preview Queue Worker → Run workflow. It processes at most one queued task per run. GitHub can delay scheduled runs, so task execution is not real-time. The worker uses the service-role key only inside the GitHub-hosted runner; it is never sent to the browser or API service.

Because the repository is public, standard GitHub-hosted runner usage for this workflow is free under GitHub's public-repository Actions policy. Do not switch to larger runners.

## 4. Verify

1. Open `https://YOUR-RENDER-HOSTNAME.onrender.com/health/live`; expect `{"status":"alive"}`.
2. Open the root URL and confirm the Georgian dashboard loads.
3. Register a test account and confirm its email.
4. Create an organization and submit one low-cost task.
5. In GitHub Actions, start **Free Preview Queue Worker** manually once, or wait for the next scheduled run.
6. Confirm the task status changes from submitted to running/completed and inspect the result in the dashboard.
7. Confirm usage events appear in the dashboard.

The readiness endpoint `/health/ready` intentionally returns HTTP 503 until production gates are completed. Do not treat that as a successful production-readiness check.

## Important limitations

- Render Free web services sleep after inactivity and can be restarted; first requests may be slow.
- The queue worker is scheduled, not continuously running. GitHub may delay cron runs and only one task is processed per run.
- Supabase Free has plan limits and is not a production availability guarantee.
- AI provider requests can still consume provider quota and may incur provider-side charges. Set provider-side usage limits where available and use small test tasks.
- No Stripe webhook or checkout service is deployed; billing is disabled.
- This topology is for a private test/demo workflow only. It is not suitable for an SLA, high-volume queue, or commercial customer launch.
- Upgrade to a continuously running paid worker and always-on API only after the end-to-end tests pass and the owner approves the exact price.
