\set ON_ERROR_STOP on

-- Create a task as tenant A, then write usage only through the trusted worker RPC.
reset role;
create temporary table usage_test_task (id uuid);
grant select, insert on usage_test_task to authenticated, service_role;
set role authenticated;
select set_config('request.jwt.claim.sub', '11111111-1111-4111-8111-111111111111', false);

insert into usage_test_task
select id
from public.create_organization_task(
    '20000000-0000-4000-8000-000000000001',
    'Usage ledger test task',
    'Create one tenant task to verify usage accounting.',
    array['finance'],
    'usage-ledger-test-key-000001'
);

reset role;
set role service_role;

do $$
declare
    task_id uuid;
    first_count integer;
    replay_count integer;
begin
    select id into task_id from usage_test_task;

    first_count := public.record_organization_task_usage(
        '20000000-0000-4000-8000-000000000001',
        task_id,
        '[{
            "event_id":"50000000-0000-4000-8000-000000000001",
            "provider":"groq",
            "model":"test-model",
            "agent":"finance_analyst",
            "prompt_tokens":100,
            "completion_tokens":25,
            "total_tokens":125,
            "request_id":"provider-request-1"
        }]'::jsonb
    );
    if first_count <> 1 then
        raise exception 'usage event was not inserted exactly once: %', first_count;
    end if;

    replay_count := public.record_organization_task_usage(
        '20000000-0000-4000-8000-000000000001',
        task_id,
        '[{
            "event_id":"50000000-0000-4000-8000-000000000001",
            "provider":"groq",
            "model":"test-model",
            "agent":"finance_analyst",
            "prompt_tokens":100,
            "completion_tokens":25,
            "total_tokens":125,
            "request_id":"provider-request-1"
        }]'::jsonb
    );
    if replay_count <> 0 then
        raise exception 'replayed usage event was double-counted: %', replay_count;
    end if;

    begin
        perform public.record_organization_task_usage(
            '20000000-0000-4000-8000-000000000002',
            task_id,
            '[]'::jsonb
        );
        raise exception 'cross-tenant usage write was accepted';
    exception
        when invalid_parameter_value then null;
    end;
end;
$$;

reset role;
set role authenticated;
select set_config('request.jwt.claim.sub', '11111111-1111-4111-8111-111111111111', false);

do $$
declare
    visible_count integer;
begin
    select count(*) into visible_count
    from public.organization_task_usage_events
    where organization_id = '20000000-0000-4000-8000-000000000001';
    if visible_count <> 1 then
        raise exception 'tenant A cannot read its own usage event';
    end if;
end;
$$;

select set_config('request.jwt.claim.sub', '22222222-2222-4222-8222-222222222222', false);

do $$
declare
    visible_count integer;
begin
    select count(*) into visible_count
    from public.organization_task_usage_events
    where organization_id = '20000000-0000-4000-8000-000000000001';
    if visible_count <> 0 then
        raise exception 'tenant B can see tenant A usage';
    end if;
end;
$$;

reset role;
select 'tenant AI usage metering checks passed' as result;
