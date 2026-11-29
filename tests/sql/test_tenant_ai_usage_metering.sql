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
    v_task_id uuid;
    first_count integer;
    replay_count integer;
    unknown_count integer;
begin
    select id into v_task_id from usage_test_task;

    first_count := public.record_organization_task_usage(
        '20000000-0000-4000-8000-000000000001',
        v_task_id,
        '[{
            "event_id":"50000000-0000-4000-8000-000000000001",
            "provider":"groq",
            "model":"openai/gpt-oss-120b",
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
        v_task_id,
        '[{
            "event_id":"50000000-0000-4000-8000-000000000001",
            "provider":"groq",
            "model":"openai/gpt-oss-120b",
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

    unknown_count := public.record_organization_task_usage(
        '20000000-0000-4000-8000-000000000001',
        v_task_id,
        '[{
            "event_id":"50000000-0000-4000-8000-000000000002",
            "provider":"openrouter",
            "model":"unpriced-model",
            "agent":"finance_analyst",
            "prompt_tokens":10,
            "completion_tokens":5,
            "total_tokens":15
        }]'::jsonb
    );
    if unknown_count <> 1 then
        raise exception 'unpriced usage event was not recorded';
    end if;

    begin
        perform public.record_organization_task_usage(
            '20000000-0000-4000-8000-000000000002',
            v_task_id,
            '[]'::jsonb
        );
        raise exception 'cross-tenant usage write was accepted';
    exception
        when invalid_parameter_value then null;
    end;
end;
$$;

reset role;

-- A future-dated event must use the new Gemini rate from 2027-01-01.
insert into public.organization_task_usage_events (
    event_id, organization_id, task_id, provider, model, agent,
    prompt_tokens, completion_tokens, total_tokens, created_at
)
select
    '50000000-0000-4000-8000-000000000003',
    '20000000-0000-4000-8000-000000000001',
    id,
    'gemini',
    'gemini-3.8-flash',
    'finance_analyst',
    100,
    25,
    125,
    '2027-01-02 00:00:00+00'
from usage_test_task;

do $$
declare
    known_cost numeric;
    unknown_cost numeric;
    future_cost numeric;
    future_price_count integer;
    v_task_id uuid;
begin
    select id into v_task_id from usage_test_task;

    select cost_usd into known_cost
    from public.organization_task_usage_events
    where organization_task_usage_events.task_id = v_task_id
      and event_id = '50000000-0000-4000-8000-000000000001';
    if known_cost is distinct from 0.000030000000::numeric then
        raise exception 'Groq usage cost snapshot is incorrect: %', known_cost;
    end if;

    select cost_usd into unknown_cost
    from public.organization_task_usage_events
    where organization_task_usage_events.task_id = v_task_id
      and event_id = '50000000-0000-4000-8000-000000000002';
    if unknown_cost is not null then
        raise exception 'unpriced model must not receive an invented cost';
    end if;

    select cost_usd into future_cost
    from public.organization_task_usage_events
    where event_id = '50000000-0000-4000-8000-000000000003';
    if future_cost is distinct from 0.000337500000::numeric then
        raise exception 'future Gemini price snapshot is incorrect: %', future_cost;
    end if;

    select count(*) into future_price_count
    from public.ai_model_price_book
    where provider = 'gemini'
      and model = 'gemini-3.8-flash'
      and effective_from = '2027-01-01 00:00:00+00'
      and input_usd_per_million = 1.50
      and output_usd_per_million = 7.50;
    if future_price_count <> 1 then
        raise exception 'future Gemini price change was not versioned correctly';
    end if;
end;
$$;

set role authenticated;
select set_config('request.jwt.claim.sub', '11111111-1111-4111-8111-111111111111', false);

do $$
declare
    visible_count integer;
begin
    select count(*) into visible_count
    from public.organization_task_usage_events
    where organization_id = '20000000-0000-4000-8000-000000000001';
    if visible_count <> 3 then
        raise exception 'tenant A cannot read all of its own usage events';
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
select 'tenant AI usage metering and pricing checks passed' as result;
