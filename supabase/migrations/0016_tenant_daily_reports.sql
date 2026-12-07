-- Tenant-scoped daily autonomous reports, explicitly enabled per member.
-- The scheduler only enqueues work; the existing worker executes it under tenant quotas.
begin;

alter table public.organization_member_preferences
    add column if not exists daily_reports_enabled boolean not null default false;

create index if not exists organization_member_preferences_daily_enabled_idx
    on public.organization_member_preferences (organization_id, user_id)
    where daily_reports_enabled = true;

create or replace function public.enqueue_daily_organization_reports(
    p_run_at timestamptz default now()
)
returns table (
    organization_id uuid,
    user_id uuid,
    task_id uuid,
    outcome text,
    requested_departments text[]
)
language plpgsql
security definer
set search_path = pg_catalog, public
as $$
declare
    preference_row record;
    subscription_row public.organization_subscriptions%rowtype;
    plan_row public.ai_subscription_plans%rowtype;
    task_row public.organization_tasks%rowtype;
    local_run_date date;
    daily_key text;
    selected_departments text[];
    tasks_used integer;
    active_tasks integer;
    monthly_ai_cost numeric;
    unpriced_usage_count bigint;
    existing_task_id uuid;
begin
    if p_run_at is null then
        raise exception 'run timestamp is required' using errcode = '22023';
    end if;

    -- Georgia's standard business day: 08:00 Asia/Tbilisi via the scheduled workflow.
    for preference_row in
        select
            preference.organization_id,
            preference.user_id,
            preference.interested_departments,
            organization.created_by as organization_owner
        from public.organization_member_preferences as preference
        join public.organization_memberships as membership
          on membership.organization_id = preference.organization_id
         and membership.user_id = preference.user_id
         and membership.status = 'active'
        join public.organizations as organization
          on organization.id = preference.organization_id
        where preference.daily_reports_enabled = true
          and cardinality(preference.interested_departments) > 0
        order by preference.organization_id, preference.user_id
    loop
        local_run_date := (p_run_at at time zone 'Asia/Tbilisi')::date;
        daily_key := 'daily:' || local_run_date::text || ':' || preference_row.user_id::text;

        -- Pentesting is intentionally excluded from unattended runs until a
        -- per-organization written scope and CEO authorization are recorded.
        select coalesce(array_agg(department order by department), '{}'::text[])
          into selected_departments
          from unnest(preference_row.interested_departments) as item(department)
         where department <> 'pentester';

        if cardinality(selected_departments) = 0 then
            organization_id := preference_row.organization_id;
            user_id := preference_row.user_id;
            task_id := null;
            outcome := 'PENTESTER_SCOPE_REQUIRED';
            requested_departments := '{}'::text[];
            return next;
            continue;
        end if;

        select task.id into existing_task_id
          from public.organization_tasks as task
         where task.organization_id = preference_row.organization_id
           and task.created_by = preference_row.user_id
           and task.idempotency_key = daily_key;

        if existing_task_id is not null then
            organization_id := preference_row.organization_id;
            user_id := preference_row.user_id;
            task_id := existing_task_id;
            outcome := 'ALREADY_ENQUEUED';
            requested_departments := selected_departments;
            return next;
            existing_task_id := null;
            continue;
        end if;

        select subscription.* into subscription_row
          from public.organization_subscriptions as subscription
         where subscription.organization_id = preference_row.organization_id
         for update;

        if not found or subscription_row.status not in ('active', 'trialing') then
            organization_id := preference_row.organization_id;
            user_id := preference_row.user_id;
            task_id := null;
            outcome := 'SUBSCRIPTION_INACTIVE';
            requested_departments := selected_departments;
            return next;
            continue;
        end if;

        select plan.* into plan_row
          from public.ai_subscription_plans as plan
         where plan.plan_code = subscription_row.plan_code;

        if not found then
            organization_id := preference_row.organization_id;
            user_id := preference_row.user_id;
            task_id := null;
            outcome := 'PLAN_UNAVAILABLE';
            requested_departments := selected_departments;
            return next;
            continue;
        end if;

        -- Match the existing task-intake behavior: free plans roll over on first use.
        if subscription_row.plan_code = 'free'
           and subscription_row.current_period_end <= p_run_at then
            update public.organization_subscriptions as subscription
               set current_period_start = p_run_at,
                   current_period_end = p_run_at + interval '1 month',
                   updated_at = p_run_at
             where subscription.organization_id = preference_row.organization_id
            returning subscription.* into subscription_row;
        end if;

        if subscription_row.current_period_end <= p_run_at then
            organization_id := preference_row.organization_id;
            user_id := preference_row.user_id;
            task_id := null;
            outcome := 'SUBSCRIPTION_INACTIVE';
            requested_departments := selected_departments;
            return next;
            continue;
        end if;

        select count(*) into tasks_used
          from public.organization_tasks as task
         where task.organization_id = preference_row.organization_id
           and task.created_at >= subscription_row.current_period_start
           and task.created_at < subscription_row.current_period_end;

        select count(*) into active_tasks
          from public.organization_tasks as task
         where task.organization_id = preference_row.organization_id
           and task.status in ('submitted', 'queued', 'running');

        select coalesce(sum(usage.cost_usd), 0),
               count(*) filter (where usage.cost_usd is null)
          into monthly_ai_cost, unpriced_usage_count
          from public.organization_task_usage_events as usage
         where usage.organization_id = preference_row.organization_id
           and usage.created_at >= subscription_row.current_period_start
           and usage.created_at < subscription_row.current_period_end;

        if tasks_used >= plan_row.monthly_task_limit then
            outcome := 'MONTHLY_TASK_LIMIT';
        elsif active_tasks >= plan_row.concurrent_task_limit then
            outcome := 'ACTIVE_TASK_LIMIT';
        elsif unpriced_usage_count > 0 then
            outcome := 'UNPRICED_AI_USAGE_REVIEW';
        elsif monthly_ai_cost >= plan_row.monthly_ai_budget_usd then
            outcome := 'MONTHLY_AI_BUDGET_LIMIT';
        else
            outcome := null;
        end if;

        if outcome is not null then
            organization_id := preference_row.organization_id;
            user_id := preference_row.user_id;
            task_id := null;
            requested_departments := selected_departments;
            return next;
            continue;
        end if;

        insert into public.organization_tasks (
            organization_id,
            created_by,
            title,
            description,
            requested_departments,
            idempotency_key
        ) values (
            preference_row.organization_id,
            preference_row.user_id,
            'ყოველდღიური AI ანგარიში — ' || local_run_date::text,
            'მოამზადე ამ ორგანიზაციის ყოველდღიური ანგარიში მხოლოდ მომხმარებლის მიერ არჩეული დეპარტამენტებისთვის: '
            || array_to_string(selected_departments, ', ')
            || E'. გამოიყენე ხელმისაწვდომი და გადამოწმებადი წყაროები; მკაფიოდ გამოყავი ფაქტები, ვარაუდები და გადაუმოწმებელი საკითხები. '
            || E'არ განახორციელო გარე მოქმედებები, შესყიდვები, შეტყობინებები, გამოქვეყნება ან სისტემებზე აქტიური ტესტირება. '
            || E'ყველა შედეგი მოამზადე ქართულად, პრაქტიკული რეკომენდაციებით და მტკიცებულებების/წყაროების მითითებით. '
            || E'ფინანსური, სატენდერო და სხვა გადაწყვეტილებები დატოვე ადამიანის/ორგანიზაციის უფლებამოსილი ხელმძღვანელის დასამტკიცებლად.',
            selected_departments,
            daily_key
        )
        on conflict on constraint organization_tasks_idempotency_unique do nothing
        returning * into task_row;

        organization_id := preference_row.organization_id;
        user_id := preference_row.user_id;
        task_id := task_row.id;
        outcome := case when task_row.id is null then 'ALREADY_ENQUEUED' else 'ENQUEUED' end;
        requested_departments := selected_departments;
        return next;
    end loop;

    return;
end;
$$;

revoke all on function public.enqueue_daily_organization_reports(timestamptz)
    from public, anon, authenticated;
grant execute on function public.enqueue_daily_organization_reports(timestamptz)
    to service_role;

commit;
