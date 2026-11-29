-- Subscription entitlements and atomic organization task quotas.
begin;

create table if not exists public.ai_subscription_plans (
    plan_code text primary key check (plan_code ~ '^[a-z0-9_-]{2,40}$'),
    display_name text not null check (char_length(display_name) between 2 and 80),
    monthly_price_usd numeric(10,2) not null check (monthly_price_usd >= 0),
    monthly_task_limit integer not null check (monthly_task_limit >= 1),
    concurrent_task_limit integer not null check (concurrent_task_limit between 1 and 100),
    is_public boolean not null default true,
    sales_enabled boolean not null default false,
    created_at timestamptz not null default now()
);

insert into public.ai_subscription_plans (
    plan_code, display_name, monthly_price_usd,
    monthly_task_limit, concurrent_task_limit, is_public, sales_enabled
) values
    ('free', 'Free', 0.00, 10, 1, true, true),
    ('starter', 'Starter', 19.00, 100, 3, true, false),
    ('pro', 'Pro', 49.00, 500, 10, true, false),
    ('business', 'Business', 149.00, 2000, 30, true, false)
on conflict (plan_code) do nothing;

create table if not exists public.organization_subscriptions (
    organization_id uuid primary key references public.organizations(id) on delete cascade,
    plan_code text not null references public.ai_subscription_plans(plan_code),
    status text not null default 'active'
        check (status in ('active', 'trialing', 'past_due', 'canceled')),
    billing_provider text check (billing_provider is null or billing_provider in ('stripe', 'manual')),
    billing_customer_id text,
    billing_subscription_id text,
    current_period_start timestamptz not null,
    current_period_end timestamptz not null,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    constraint organization_subscription_period_valid
        check (current_period_end > current_period_start)
);

create index if not exists organization_subscriptions_plan_status_idx
    on public.organization_subscriptions (plan_code, status);

alter table public.ai_subscription_plans enable row level security;
revoke all on public.ai_subscription_plans from public, anon, authenticated;
grant select on public.ai_subscription_plans to authenticated;

drop policy if exists ai_subscription_plans_public_read on public.ai_subscription_plans;
create policy ai_subscription_plans_public_read
    on public.ai_subscription_plans
    for select to authenticated
    using (is_public);

alter table public.organization_subscriptions enable row level security;
revoke all on public.organization_subscriptions from public, anon, authenticated;
grant select on public.organization_subscriptions to authenticated;

drop policy if exists organization_subscriptions_select_member on public.organization_subscriptions;
create policy organization_subscriptions_select_member
    on public.organization_subscriptions
    for select to authenticated
    using (app_private.is_organization_member(organization_id));

create or replace function app_private.initialize_organization_subscription()
returns trigger
language plpgsql
security definer
set search_path = pg_catalog, public
as $$
declare
    period_start timestamptz := date_trunc('month', now());
begin
    insert into public.organization_subscriptions (
        organization_id, plan_code, status, billing_provider,
        current_period_start, current_period_end
    ) values (
        new.id, 'free', 'active', 'manual',
        period_start, period_start + interval '1 month'
    )
    on conflict (organization_id) do nothing;
    return new;
end;
$$;

drop trigger if exists organizations_initialize_subscription on public.organizations;
create trigger organizations_initialize_subscription
    after insert on public.organizations
    for each row execute function app_private.initialize_organization_subscription();

-- Existing tenants receive the Free plan until a verified billing integration upgrades them.
insert into public.organization_subscriptions (
    organization_id, plan_code, status, billing_provider,
    current_period_start, current_period_end
)
select
    organization.id, 'free', 'active', 'manual',
    date_trunc('month', now()), date_trunc('month', now()) + interval '1 month'
from public.organizations as organization
on conflict (organization_id) do nothing;

revoke all on function app_private.initialize_organization_subscription()
    from public, anon, authenticated;

-- Replace the intake RPC so quota checks and task insertion share one locked transaction.
drop function if exists public.create_organization_task(uuid, text, text, text[], text);

create function public.create_organization_task(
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
    if exists (
        select 1 from unnest(p_requested_departments) as d(department)
        where d.department not in (
            'media', 'tenders', 'finance', 'business', 'pentester', 'technical', 'audit'
        )
    ) then
        raise exception 'unsupported department' using errcode = '22023';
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
           set current_period_start = date_trunc('month', now()),
               current_period_end = date_trunc('month', now()) + interval '1 month',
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

commit;
