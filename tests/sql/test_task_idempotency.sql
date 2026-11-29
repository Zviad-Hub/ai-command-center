\set ON_ERROR_STOP on

-- Same key and payload returns the original task; changed payload is rejected.
reset role;
set role authenticated;
select set_config('request.jwt.claim.sub', '11111111-1111-4111-8111-111111111111', false);

do $$
declare
    first_id uuid;
    replay_id uuid;
    was_replayed boolean;
begin
    select id, replayed into first_id, was_replayed
    from public.create_organization_task(
        '20000000-0000-4000-8000-000000000001',
        'Idempotent task',
        'Create this task exactly once despite retries.',
        array['finance'],
        'idempotency-test-key-0001'
    );
    if first_id is null or was_replayed then
        raise exception 'first task submission was not recorded as new';
    end if;

    select id, replayed into replay_id, was_replayed
    from public.create_organization_task(
        '20000000-0000-4000-8000-000000000001',
        'Idempotent task',
        'Create this task exactly once despite retries.',
        array['finance'],
        'idempotency-test-key-0001'
    );
    if replay_id <> first_id or not was_replayed then
        raise exception 'identical retry did not return the original task';
    end if;

    begin
        perform * from public.create_organization_task(
            '20000000-0000-4000-8000-000000000001',
            'Different task payload',
            'This must not overwrite the original task.',
            array['finance'],
            'idempotency-test-key-0001'
        );
        raise exception 'reused key with different payload was accepted';
    exception
        when invalid_parameter_value then null;
    end;

    begin
        insert into public.organization_tasks (organization_id, title, description)
        values (
            '20000000-0000-4000-8000-000000000001',
            'Direct insert',
            'Direct client task inserts must be disabled.'
        );
        raise exception 'direct client task insert was accepted';
    exception
        when insufficient_privilege then null;
    end;
end;
$$;

select set_config('request.jwt.claim.sub', '22222222-2222-4222-8222-222222222222', false);

do $$
begin
    begin
        perform * from public.create_organization_task(
            '20000000-0000-4000-8000-000000000001',
            'Cross tenant task',
            'Tenant B must not create a task inside tenant A.',
            array['finance'],
            'cross-tenant-test-key-0001'
        );
        raise exception 'cross-tenant task creation was accepted';
    exception
        when insufficient_privilege then null;
    end;
end;
$$;

reset role;
select 'idempotent tenant task intake checks passed' as result;
