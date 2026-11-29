-- Soft monthly AI cost admission guard using verified token price snapshots.
begin;

alter table public.ai_subscription_plans
    add column if not exists monthly_ai_budget_usd numeric(12,2) not null default 0.00;

update public.ai_subscription_plans
set monthly_ai_budget_usd = 0.00
where monthly_ai_budget_usd is null;

alter table public.ai_subscription_plans
    alter column monthly_ai_budget_usd set default 0.00,
    alter column monthly_ai_budget_usd set not null;

do $$
begin
    if not exists (
        select 1 from pg_constraint
        where conname = 'ai_subscription_plans_monthly_ai_budget_nonnegative'
          and conrelid = 'public.ai_subscription_plans'::regclass
    ) then
        alter table public.ai_subscription_plans
            add constraint ai_subscription_plans_monthly_ai_budget_nonnegative
            check (monthly_ai_budget_usd >= 0);
    end if;
end;
$$;

-- Initial internal provider-cost thresholds; these are not customer-visible plan prices.
update public.ai_subscription_plans
set monthly_ai_budget_usd = case plan_code
    when 'free' then 1.00
    when 'starter' then 5.00
    when 'pro' then 20.00
    when 'business' then 60.00
    else monthly_ai_budget_usd
end
where plan_code in ('free', 'starter', 'pro', 'business');

create or replace function public.create_organization_task(
    p_organization_id uuid,
    p_title text,
    p_description text,
    p_requested_departments text[],
    p_idempotency_key text
)
returns table (
    id uuid,
    organization_id uuid,
    title text,
    requested_departments text[],
    status text,
    created_at timestamptz,
    replayed boolean,
    quota_code text
)
language plpgsql
security definer
set search_path = pg_catalog, public
as $$
declare
    caller_id uuid := auth.uid();
    subscription_row public.organization_subscriptions%rowtype;
    plan_row public.ai_subscription_plans%rowtype;
    task_row public.organization_tasks%rowtype;
    was_replayed boolean := false;
    tasks_used integer := 0;
    active_tasks integer := 0;
    monthly_ai_cost numeric := 0;
    unpriced_usage_count bigint := 0;
begin
    if caller_id is null then
        raise exception 'authentication required' using errcode = '42501';
    end if;
    if p_organization_id is null
       or not app_private.is_organization_member(p_organization_id) then
        raise exception 'organization membership required' using errcode = '42501';
    end if;
    if p_idempotency_key is null
       or p_idempotency_key !~ '^[A-Za-z0-9._:-]{16,128}$' then
        raise exception 'invalid idempotency key' using errcode = '22023';
    end if;
    if p_title is null or char_length(btrim(p_title)) not between 3 and 160
       or p_description is null or char_length(btrim(p_description)) not between 10 and 12000 then
        raise exception 'invalid task content' using errcode = '22023';
    end if;
    if p_requested_departments is null then
        p_requested_departments := '{}'::text[];
    end if;
    if cardinality(p_requested_departments) <> (
        select count(distinct department) from unnest(p_requested_departments) as d(department)
    ) then
        raise exception 'duplicate departments are not allowed' using errcode = '22023';
    end if;
    if cardinality(p_requested_departments) > 7 or exists (
        select 1 from unnest(p_requested_departments) as d(department)
        where d.department is null or d.department not in (
            'media', 'tenders', 'finance', 'business', 'pentester', 'technical', 'audit'
        )
    ) then
        raise exception 'unsupported department selection' using errcode = '22023';
    end if;

    -- Serialize task creation per organization, preventing concurrent quota oversubscription.
    select subscription.* into subscription_row
    from public.organization_subscriptions as subscription
    where subscription.organization_id = p_organization_id
    for update;
    if not found then
        raise exception 'organization subscription is not initialized';
    end if;

    -- A retry of an already accepted request is returned even if the plan is now at its limit.
    select task.* into task_row
    from public.organization_tasks as task
    where task.organization_id = p_organization_id
      and task.created_by = caller_id
      and task.idempotency_key = p_idempotency_key
    for update;
    if found then
        if task_row.title <> btrim(p_title)
           or task_row.description <> btrim(p_description)
           or task_row.requested_departments <> p_requested_departments then
            raise exception 'idempotency key was reused with different task content'
                using errcode = '22023';
        end if;
        was_replayed := true;
        return query
        select task_row.id, task_row.organization_id, task_row.title,
               task_row.requested_departments, task_row.status, task_row.created_at,
               was_replayed, null::text;
        return;
    end if;

    select plan.* into plan_row
    from public.ai_subscription_plans as plan
    where plan.plan_code = subscription_row.plan_code;
    if not found then
        raise exception 'organization subscription plan is invalid';
    end if;

    -- Free subscriptions roll over automatically on the first request of a new month.
    if subscription_row.plan_code = 'free'
       and subscription_row.current_period_end <= now() then
        update public.organization_subscriptions
           set current_period_start = now(),
               current_period_end = now() + interval '1 month',
               updated_at = now()
         where organization_id = p_organization_id
        returning * into subscription_row;
    end if;

    if subscription_row.status not in ('active', 'trialing')
       or subscription_row.current_period_end <= now() then
        return query
        select null::uuid, p_organization_id, btrim(p_title), p_requested_departments,
               null::text, null::timestamptz, false, 'SUBSCRIPTION_INACTIVE'::text;
        return;
    end if;

    -- Admission guard uses verified token list-price snapshots for the active billing period.
    -- Unknown model prices fail closed. Already-running tasks may still finish above this threshold.
    select coalesce(sum(usage.cost_usd), 0),
               count(*) filter (where usage.cost_usd is null)
          into monthly_ai_cost, unpriced_usage_count
        from public.organization_task_usage_events as usage
        where usage.organization_id = p_organization_id
          and usage.created_at >= subscription_row.current_period_start
          and usage.created_at < subscription_row.current_period_end;

    if unpriced_usage_count > 0 then
            return query
            select null::uuid, p_organization_id, btrim(p_title), p_requested_departments,
                   null::text, null::timestamptz, false, 'UNPRICED_AI_USAGE_REVIEW'::text;
            return;
    end if;

    if monthly_ai_cost >= plan_row.monthly_ai_budget_usd then
            return query
            select null::uuid, p_organization_id, btrim(p_title), p_requested_departments,
                   null::text, null::timestamptz, false, 'MONTHLY_AI_BUDGET_LIMIT'::text;
            return;
    end if;

    select count(*) into tasks_used
    from public.organization_tasks as task
    where task.organization_id = p_organization_id
      and task.created_at >= subscription_row.current_period_start
      and task.created_at < subscription_row.current_period_end;

    if tasks_used >= plan_row.monthly_task_limit then
        return query
        select null::uuid, p_organization_id, btrim(p_title), p_requested_departments,
               null::text, null::timestamptz, false, 'MONTHLY_TASK_LIMIT'::text;
        return;
    end if;

    select count(*) into active_tasks
    from public.organization_tasks as task
    where task.organization_id = p_organization_id
      and task.status in ('submitted', 'queued', 'running');

    if active_tasks >= plan_row.concurrent_task_limit then
        return query
        select null::uuid, p_organization_id, btrim(p_title), p_requested_departments,
               null::text, null::timestamptz, false, 'ACTIVE_TASK_LIMIT'::text;
        return;
    end if;

    insert into public.organization_tasks (
        organization_id, created_by, title, description, requested_departments, idempotency_key
    ) values (
        p_organization_id, caller_id, btrim(p_title), btrim(p_description),
        p_requested_departments, p_idempotency_key
    )
    returning * into task_row;

    return query
    select task_row.id, task_row.organization_id, task_row.title,
           task_row.requested_departments, task_row.status, task_row.created_at,
           false, null::text;
end;
$$;


revoke all on function public.create_organization_task(uuid, text, text, text[], text)
    from public, anon;
grant execute on function public.create_organization_task(uuid, text, text, text[], text)
    to authenticated;

create or replace function public.record_organization_task_usage(
    p_organization_id uuid,
    p_task_id uuid,
    p_events jsonb
)
returns integer
language plpgsql
security definer
set search_path = pg_catalog, public
as $$
declare
    inserted_count integer := 0;
    event_count integer := 0;
begin
    if p_organization_id is null or p_task_id is null
       or p_events is null or jsonb_typeof(p_events) <> 'array'
       or pg_column_size(p_events) > 1048576 then
        raise exception 'invalid usage payload' using errcode = '22023';
    end if;
    select jsonb_array_length(p_events) into event_count;
    if event_count > 500 then
        raise exception 'too many usage events' using errcode = '22023';
    end if;
    -- Serialize usage inserts with task admission checks for this organization.
    perform 1
    from public.organization_subscriptions as subscription
    where subscription.organization_id = p_organization_id
    for update;
    if not found then
        raise exception 'organization subscription is not initialized';
    end if;

    if not exists (
        select 1 from public.organization_tasks as task
        where task.id = p_task_id and task.organization_id = p_organization_id
    ) then
        raise exception 'task organization mismatch' using errcode = '22023';
    end if;

    insert into public.organization_task_usage_events (
        event_id, organization_id, task_id, provider, model, agent,
        prompt_tokens, completion_tokens, total_tokens, request_id
    )
    select
        event.event_id, p_organization_id, p_task_id,
        lower(event.provider), event.model, lower(event.agent),
        event.prompt_tokens, event.completion_tokens, event.total_tokens, event.request_id
    from jsonb_to_recordset(p_events) as event(
        event_id uuid, provider text, model text, agent text,
        prompt_tokens bigint, completion_tokens bigint, total_tokens bigint, request_id text
    )
    on conflict (task_id, event_id) do nothing;

    get diagnostics inserted_count = row_count;
    return inserted_count;
end;
$$;


revoke all on function public.record_organization_task_usage(uuid, uuid, jsonb)
    from public, anon, authenticated;
grant execute on function public.record_organization_task_usage(uuid, uuid, jsonb)
    to service_role;

commit;
