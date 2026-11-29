\set ON_ERROR_STOP on

-- Claiming is atomic and restricted to the trusted worker role.
reset role;
set role service_role;

do $$
declare
    claimed public.organization_tasks%rowtype;
    completion_status text;
begin
    select * into claimed
    from public.claim_next_organization_task(300);

    if claimed.id is null then
        raise exception 'worker failed to claim an eligible tenant task';
    end if;
    if claimed.status <> 'running' or claimed.attempt_count <> 1
       or claimed.claim_token is null or claimed.lease_expires_at is null then
        raise exception 'claimed task is missing lease metadata';
    end if;

    completion_status := public.finish_organization_task(
        claimed.id,
        claimed.claim_token,
        true,
        jsonb_build_object('run_status', 'FINISHED', 'human_review_required', true),
        null,
        30
    );

    if completion_status <> 'completed' then
        raise exception 'valid worker completion failed: %', completion_status;
    end if;

    completion_status := public.finish_organization_task(
        claimed.id,
        claimed.claim_token,
        true,
        jsonb_build_object('run_status', 'FINISHED'),
        null,
        30
    );

    if completion_status <> 'STALE_CLAIM' then
        raise exception 'stale worker claim was accepted';
    end if;
end;
$$;

reset role;
set role authenticated;
select set_config('request.jwt.claim.sub', '11111111-1111-4111-8111-111111111111', false);

do $$
declare
    task_result jsonb;
begin
    begin
        select result into task_result
        from public.organization_tasks
        where id = '30000000-0000-4000-8000-000000000001';
        raise exception 'customer unexpectedly read private worker result';
    exception
        when insufficient_privilege then null;
    end;
end;
$$;

reset role;
select 'durable task queue claim/completion checks passed' as result;
