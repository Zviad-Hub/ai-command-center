\set ON_ERROR_STOP on

-- The auth fixture supplies these deterministic users for PostgreSQL CI.
insert into auth.users (id) values
    ('11111111-1111-4111-8111-111111111111'),
    ('22222222-2222-4222-8222-222222222222')
on conflict (id) do nothing;

-- Seed two isolated tenants as the privileged migration/test role.
reset role;
insert into public.organizations (id, name, created_by)
values
    ('20000000-0000-4000-8000-000000000001', 'Task Org A', '11111111-1111-4111-8111-111111111111'),
    ('20000000-0000-4000-8000-000000000002', 'Task Org B', '22222222-2222-4222-8222-222222222222')
on conflict (id) do nothing;

insert into public.organization_memberships (organization_id, user_id, role, status)
values
    ('20000000-0000-4000-8000-000000000001', '11111111-1111-4111-8111-111111111111', 'owner', 'active'),
    ('20000000-0000-4000-8000-000000000002', '22222222-2222-4222-8222-222222222222', 'owner', 'active')
on conflict (organization_id, user_id) do nothing;

-- Give the shared tenant RLS fixtures generous test-only quotas so later
-- independent SQL tests do not consume one another's Free-plan allowance.
insert into public.ai_subscription_plans (
    plan_code, display_name, monthly_price_usd,
    monthly_task_limit, concurrent_task_limit, is_public, sales_enabled,
    monthly_ai_budget_usd
) values (
    'test_unlimited', 'Test Unlimited', 0, 1000, 100, false, false, 10000.00
)
on conflict (plan_code) do update
set monthly_task_limit = excluded.monthly_task_limit,
    concurrent_task_limit = excluded.concurrent_task_limit,
    monthly_ai_budget_usd = excluded.monthly_ai_budget_usd;

update public.organization_subscriptions
set plan_code = 'test_unlimited'
where organization_id in (
    '20000000-0000-4000-8000-000000000001',
    '20000000-0000-4000-8000-000000000002'
);

-- Tenant A can create and read its own task.
set role authenticated;
select set_config('request.jwt.claim.sub', '11111111-1111-4111-8111-111111111111', false);

select id
from public.create_organization_task(
    '20000000-0000-4000-8000-000000000001',
    'Private task A',
    'A task visible only inside organization A.',
    array['finance'],
    'tenant-a-task-key-000001'
);

do $$
declare
    visible_count integer;
begin
    select count(*) into visible_count
    from public.organization_tasks
    where organization_id = '20000000-0000-4000-8000-000000000001';

    if visible_count <> 1 then
        raise exception 'tenant A cannot read its own task';
    end if;

    select count(*) into visible_count
    from public.organization_tasks
    where organization_id = '20000000-0000-4000-8000-000000000002';

    if visible_count <> 0 then
        raise exception 'tenant A can read tenant B tasks';
    end if;
end;
$$;

-- Tenant B cannot read or insert into tenant A.
select set_config('request.jwt.claim.sub', '22222222-2222-4222-8222-222222222222', false);

do $$
declare
    visible_count integer;
begin
    select count(*) into visible_count
    from public.organization_tasks
    where title = 'Private task A';

    if visible_count <> 0 then
        raise exception 'tenant B can read tenant A task';
    end if;

    begin
        insert into public.organization_tasks (
            organization_id, title, description
        )
        values (
            '20000000-0000-4000-8000-000000000001',
            'Unauthorized task',
            'A user outside this organization must not create this.'
        );
        raise exception 'cross-tenant task insert unexpectedly succeeded';
    exception
        when insufficient_privilege then null;
    end;
end;
$$;

-- Client roles cannot update or delete task records.
do $$
begin
    begin
        update public.organization_tasks
        set title = 'tampered'
        where title = 'Private task A';
        raise exception 'direct task update unexpectedly succeeded';
    exception
        when insufficient_privilege then null;
    end;

    begin
        delete from public.organization_tasks
        where id = '30000000-0000-4000-8000-000000000001';
        raise exception 'direct task delete unexpectedly succeeded';
    exception
        when insufficient_privilege then null;
    end;
end;
$$;

reset role;
select 'organization task RLS checks passed' as result;
