\set ON_ERROR_STOP on

reset role;
create temporary table ai_budget_test_orgs (budget_org_id uuid, unpriced_org_id uuid);
create temporary table ai_budget_test_tasks (budget_task_id uuid, unpriced_task_id uuid);
insert into ai_budget_test_tasks default values;
grant select, insert, update on ai_budget_test_orgs to authenticated;
grant select, insert, update on ai_budget_test_tasks to authenticated;
grant select on ai_budget_test_orgs, ai_budget_test_tasks to service_role;

set role authenticated;
select set_config('request.jwt.claim.sub', '33333333-3333-4333-8333-333333333333', false);
insert into ai_budget_test_orgs (budget_org_id, unpriced_org_id)
select
    public.create_organization('AI Budget Threshold Organization'),
    public.create_organization('Unpriced AI Usage Organization');

reset role;

insert into public.ai_subscription_plans (
    plan_code, display_name, monthly_price_usd,
    monthly_task_limit, concurrent_task_limit, is_public, sales_enabled,
    monthly_ai_budget_usd
) values
    ('budget_test', 'Budget Test', 0, 20, 10, false, false, 0.15),
    ('unpriced_test', 'Unpriced Test', 0, 20, 10, false, false, 10.00)
on conflict (plan_code) do update
set monthly_task_limit = excluded.monthly_task_limit,
    concurrent_task_limit = excluded.concurrent_task_limit,
    monthly_ai_budget_usd = excluded.monthly_ai_budget_usd;

update public.organization_subscriptions
set plan_code = 'budget_test'
where organization_id = (select budget_org_id from ai_budget_test_orgs);

update public.organization_subscriptions
set plan_code = 'unpriced_test'
where organization_id = (select unpriced_org_id from ai_budget_test_orgs);

set role authenticated;
select set_config('request.jwt.claim.sub', '33333333-3333-4333-8333-333333333333', false);

do $$
declare
    budget_org uuid;
    unpriced_org uuid;
    budget_task uuid;
    unpriced_task uuid;
    replayed boolean;
    quota_code text;
begin
    select budget_org_id, unpriced_org_id
      into budget_org, unpriced_org
    from ai_budget_test_orgs;

    select created.id, created.quota_code into budget_task, quota_code
    from public.create_organization_task(
        budget_org,
        'Budget seed task',
        'Create one task to accumulate measured model usage.',
        array['finance'],
        'budget-test-key-0000001'
    ) as created;
    if budget_task is null or quota_code is not null then
        raise exception 'initial budget test task should be accepted: %', quota_code;
    end if;
    update ai_budget_test_tasks set budget_task_id = budget_task;

    select created.id, created.quota_code into unpriced_task, quota_code
    from public.create_organization_task(
        unpriced_org,
        'Unpriced seed task',
        'Create one task to record usage for an unpriced model.',
        array['finance'],
        'unpriced-test-key-000001'
    ) as created;
    if unpriced_task is null or quota_code is not null then
        raise exception 'initial unpriced test task should be accepted: %', quota_code;
    end if;
    update ai_budget_test_tasks set unpriced_task_id = unpriced_task;
end;
$$;

reset role;
set role service_role;

do $$
declare
    budget_org uuid;
    unpriced_org uuid;
    budget_task uuid;
    unpriced_task uuid;
    inserted integer;
begin
    select budget_org_id, unpriced_org_id
      into budget_org, unpriced_org
    from ai_budget_test_orgs;
    select budget_task_id, unpriced_task_id
      into budget_task, unpriced_task
    from ai_budget_test_tasks;

    inserted := public.record_organization_task_usage(
        budget_org,
        budget_task,
        jsonb_build_array(jsonb_build_object(
            'event_id', '44444444-4444-4444-8444-444444444444',
            'provider', 'groq',
            'model', 'openai/gpt-oss-120b',
            'agent', 'finance_analyst',
            'prompt_tokens', 1000000,
            'completion_tokens', 0,
            'total_tokens', 1000000,
            'request_id', 'budget-threshold-request'
        ))
    );
    if inserted <> 1 then
        raise exception 'priced usage event was not recorded';
    end if;

    inserted := public.record_organization_task_usage(
        unpriced_org,
        unpriced_task,
        jsonb_build_array(jsonb_build_object(
            'event_id', '55555555-5555-4555-8555-555555555555',
            'provider', 'groq',
            'model', 'model-without-verified-price',
            'agent', 'finance_analyst',
            'prompt_tokens', 1000,
            'completion_tokens', 100,
            'total_tokens', 1100,
            'request_id', 'unpriced-model-request'
        ))
    );
    if inserted <> 1 then
        raise exception 'unpriced usage event was not recorded';
    end if;
end;
$$;

reset role;
set role authenticated;
select set_config('request.jwt.claim.sub', '33333333-3333-4333-8333-333333333333', false);

do $$
declare
    budget_org uuid;
    unpriced_org uuid;
    budget_task uuid;
    replay_id uuid;
    replayed boolean;
    quota_code text;
begin
    select budget_org_id, unpriced_org_id
      into budget_org, unpriced_org
    from ai_budget_test_orgs;
    select budget_task_id into budget_task from ai_budget_test_tasks;

    -- An accepted idempotent retry remains valid even after the spend threshold is reached.
    select created.id, created.replayed, created.quota_code
      into replay_id, replayed, quota_code
    from public.create_organization_task(
        budget_org,
        'Budget seed task',
        'Create one task to accumulate measured model usage.',
        array['finance'],
        'budget-test-key-0000001'
    ) as created;
    if replay_id is distinct from budget_task or replayed is not true or quota_code is not null then
        raise exception 'idempotent replay should succeed after the budget threshold';
    end if;

    select created.quota_code into quota_code
    from public.create_organization_task(
        budget_org,
        'Budget blocked task',
        'This new task should be blocked by the monthly AI cost budget.',
        array['finance'],
        'budget-test-key-0000002'
    ) as created;
    if quota_code is distinct from 'MONTHLY_AI_BUDGET_LIMIT' then
        raise exception 'monthly AI budget did not block new work: %', quota_code;
    end if;

    select created.quota_code into quota_code
    from public.create_organization_task(
        unpriced_org,
        'Unpriced blocked task',
        'This task should wait until the model price is verified.',
        array['finance'],
        'unpriced-test-key-000002'
    ) as created;
    if quota_code is distinct from 'UNPRICED_AI_USAGE_REVIEW' then
        raise exception 'unpriced model usage did not block new work: %', quota_code;
    end if;
end;
$$;

reset role;

do $$
declare
    free_budget numeric(12,2);
    starter_budget numeric(12,2);
    pro_budget numeric(12,2);
    business_budget numeric(12,2);
begin
    select monthly_ai_budget_usd into free_budget
    from public.ai_subscription_plans where plan_code = 'free';
    select monthly_ai_budget_usd into starter_budget
    from public.ai_subscription_plans where plan_code = 'starter';
    select monthly_ai_budget_usd into pro_budget
    from public.ai_subscription_plans where plan_code = 'pro';
    select monthly_ai_budget_usd into business_budget
    from public.ai_subscription_plans where plan_code = 'business';

    if free_budget is distinct from 1.00 or starter_budget is distinct from 5.00
       or pro_budget is distinct from 20.00 or business_budget is distinct from 60.00 then
        raise exception 'default plan AI budgets were not seeded correctly';
    end if;
end;
$$;

select 'monthly AI budget admission checks passed' as result;
