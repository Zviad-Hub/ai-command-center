\set ON_ERROR_STOP on

-- Seed one cancellable task and one already-running task.
reset role;
insert into public.organization_tasks (
    id, organization_id, created_by, title, description, requested_departments,
    status, claim_token, lease_expires_at
) values
(
    '40000000-0000-4000-8000-000000000001',
    '20000000-0000-4000-8000-000000000001',
    '11111111-1111-4111-8111-111111111111',
    'Pending cancellation test',
    'This pending task should be cancelled by its creator.',
    array['finance'],
    'queued', null, null
),
(
    '40000000-0000-4000-8000-000000000002',
    '20000000-0000-4000-8000-000000000001',
    '11111111-1111-4111-8111-111111111111',
    'Running cancellation test',
    'This running task must not be cancelled while a worker owns it.',
    array['finance'],
    'running', gen_random_uuid(), now() + interval '5 minutes'
);

set role authenticated;
select set_config('request.jwt.claim.sub', '11111111-1111-4111-8111-111111111111', false);

do $$
declare
    cancel_status text;
    visible_status text;
begin
    cancel_status := public.cancel_organization_task(
        '20000000-0000-4000-8000-000000000001',
        '40000000-0000-4000-8000-000000000001'
    );
    if cancel_status <> 'cancelled' then
        raise exception 'pending task was not cancelled: %', cancel_status;
    end if;

    cancel_status := public.cancel_organization_task(
        '20000000-0000-4000-8000-000000000001',
        '40000000-0000-4000-8000-000000000001'
    );
    if cancel_status <> 'ALREADY_CANCELLED' then
        raise exception 'repeated cancellation was not idempotent: %', cancel_status;
    end if;

    cancel_status := public.cancel_organization_task(
        '20000000-0000-4000-8000-000000000001',
        '40000000-0000-4000-8000-000000000002'
    );
    if cancel_status <> 'ALREADY_RUNNING' then
        raise exception 'running task was incorrectly cancellable: %', cancel_status;
    end if;

    select status into visible_status
    from public.organization_tasks
    where id = '40000000-0000-4000-8000-000000000001';
    if visible_status <> 'cancelled' then
        raise exception 'cancelled task status was not persisted';
    end if;
end;
$$;

select set_config('request.jwt.claim.sub', '22222222-2222-4222-8222-222222222222', false);

do $$
begin
    begin
        perform public.cancel_organization_task(
            '20000000-0000-4000-8000-000000000001',
            '40000000-0000-4000-8000-000000000001'
        );
        raise exception 'cross-tenant cancellation was accepted';
    exception
        when insufficient_privilege then null;
    end;
end;
$$;

reset role;
select 'pending task cancellation checks passed' as result;
