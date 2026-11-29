\set ON_ERROR_STOP on

-- A fresh organization is created through the authenticated organization RPC.
reset role;
create temporary table quota_test_org (id uuid);
create temporary table quota_test_tasks (first_task_id uuid, second_task_id uuid);
grant select, insert on quota_test_org to authenticated;
grant select, insert, update on quota_test_tasks to authenticated;

set role authenticated;
select set_config('request.jwt.claim.sub', '33333333-3333-4333-8333-333333333333', false);
insert into quota_test_org
select public.create_organization('Quota Test Organization');

reset role;

do $quota$
declare
    default_plan text;
begin
    select plan_code into default_plan
    from public.organization_subscriptions
    where organization_id = (select id from quota_test_org);
    if default_plan <> 'free' then
        raise exception 'new organization was not assigned the Free plan';
    end if;
end;
$quota$;

-- A small private test plan makes both quota boundaries deterministic.
insert into public.ai_subscription_plans (
    plan_code, display_name, monthly_price_usd,
    monthly_task_limit, concurrent_task_limit, is_public, sales_enabled,
    monthly_ai_budget_usd
) values (
    'quota_test', 'Quota Test', 0, 2, 1, false, false, 10.00
)
on conflict (plan_code) do update
set monthly_task_limit = excluded.monthly_task_limit,
    concurrent_task_limit = excluded.concurrent_task_limit,
    monthly_ai_budget_usd = excluded.monthly_ai_budget_usd;

update public.organization_subscriptions
set plan_code = 'quota_test'
where organization_id = (select id from quota_test_org);

set role authenticated;
select set_config('request.jwt.claim.sub', '33333333-3333-4333-8333-333333333333', false);

do $$
declare
    v_org_id uuid;
    v_first_id uuid;
    v_replay_id uuid;
    v_replayed boolean;
    v_quota_code text;
begin
    select id into v_org_id from quota_test_org;

    select id, replayed, quota_code
      into v_first_id, v_replayed, v_quota_code
    from public.create_organization_task(
        v_org_id,
        'Quota task one',
        'First task used to test concurrent plan limits.',
        array['finance'],
        'quota-test-key-0000001'
    );
    if v_first_id is null or v_replayed or v_quota_code is not null then
        raise exception 'first task should be accepted';
    end if;
    insert into quota_test_tasks(first_task_id) values (v_first_id);

    select quota_code into v_quota_code
    from public.create_organization_task(
        v_org_id,
        'Quota task two',
        'Second task should exceed the one-active-task limit.',
        array['finance'],
        'quota-test-key-0000002'
    );
    if v_quota_code <> 'ACTIVE_TASK_LIMIT' then
        raise exception 'concurrent task limit was not enforced: %', v_quota_code;
    end if;

    select id, replayed, quota_code
      into v_replay_id, v_replayed, v_quota_code
    from public.create_organization_task(
        v_org_id,
        'Quota task one',
        'First task used to test concurrent plan limits.',
        array['finance'],
        'quota-test-key-0000001'
    );
    if v_replay_id <> v_first_id or not v_replayed or v_quota_code is not null then
        raise exception 'idempotent retry should succeed even at the active task limit';
    end if;
end;
$$;

reset role;
update public.organization_tasks
set status = 'cancelled', updated_at = now()
where id = (select first_task_id from quota_test_tasks);

set role authenticated;
select set_config('request.jwt.claim.sub', '33333333-3333-4333-8333-333333333333', false);

do $$
declare
    v_org_id uuid;
    v_second_id uuid;
    v_quota_code text;
begin
    select id into v_org_id from quota_test_org;

    select id, quota_code into v_second_id, v_quota_code
    from public.create_organization_task(
        v_org_id,
        'Quota task two',
        'Second task is accepted after the first is cancelled.',
        array['finance'],
        'quota-test-key-0000002'
    );
    if v_second_id is null or v_quota_code is not null then
        raise exception 'task should be accepted after active slot is released';
    end if;
    update quota_test_tasks set second_task_id = v_second_id;

    select quota_code into v_quota_code
    from public.create_organization_task(
        v_org_id,
        'Quota task three',
        'Third task should exceed the monthly task limit.',
        array['finance'],
        'quota-test-key-0000003'
    );
    if v_quota_code <> 'MONTHLY_TASK_LIMIT' then
        raise exception 'monthly task limit was not enforced: %', v_quota_code;
    end if;
end;
$$;

reset role;
update public.organization_subscriptions
set status = 'canceled'
where organization_id = (select id from quota_test_org);

set role authenticated;
select set_config('request.jwt.claim.sub', '33333333-3333-4333-8333-333333333333', false);

do $$
declare
    v_org_id uuid;
    v_id uuid;
    v_replayed boolean;
    v_quota_code text;
begin
    select id into v_org_id from quota_test_org;

    select id, replayed, quota_code
      into v_id, v_replayed, v_quota_code
    from public.create_organization_task(
        v_org_id,
        'Quota task one',
        'First task used to test concurrent plan limits.',
        array['finance'],
        'quota-test-key-0000001'
    );
    if v_id is null or not v_replayed or v_quota_code is not null then
        raise exception 'idempotent retry should return its original task after cancellation';
    end if;

    select quota_code into v_quota_code
    from public.create_organization_task(
        v_org_id,
        'Quota task four',
        'New work must be blocked for an inactive subscription.',
        array['finance'],
        'quota-test-key-0000004'
    );
    if v_quota_code <> 'SUBSCRIPTION_INACTIVE' then
        raise exception 'inactive subscription did not block new tasks: %', v_quota_code;
    end if;
end;
$$;

select set_config('request.jwt.claim.sub', '11111111-1111-4111-8111-111111111111', false);

do $quota_rls$
declare
    visible_count integer;
begin
    select count(*) into visible_count
    from public.organization_subscriptions
    where organization_id = (select id from quota_test_org);
    if visible_count <> 0 then
        raise exception 'another tenant can see this organization subscription';
    end if;

    select count(*) into visible_count
    from public.ai_subscription_plans;
    if visible_count <> 4 then
        raise exception 'public plan catalog is not correctly scoped';
    end if;
end;
$quota_rls$;

reset role;
select 'organization subscription and task quota checks passed' as result;
