\set ON_ERROR_STOP on

-- Tenant A can read the completed result for its own task.
reset role;
set role authenticated;
select set_config('request.jwt.claim.sub', '11111111-1111-4111-8111-111111111111', false);

do $$
declare
    visible_count integer;
    result_value jsonb;
begin
    select count(*) into visible_count
    from public.organization_tasks
    where organization_id = '20000000-0000-4000-8000-000000000001'
      and status = 'completed';

    select result into result_value
    from public.organization_tasks
    where organization_id = '20000000-0000-4000-8000-000000000001'
      and status = 'completed'
    limit 1;

    if visible_count <> 1 or jsonb_typeof(result_value) <> 'object' then
        raise exception 'tenant A cannot read its own completed task result';
    end if;

    select count(*) into visible_count
    from public.organization_tasks
    where organization_id = '20000000-0000-4000-8000-000000000002';

    if visible_count <> 0 then
        raise exception 'tenant A can read tenant B task rows';
    end if;
end;
$$;

-- Tenant B cannot read tenant A's result through the same column grant.
select set_config('request.jwt.claim.sub', '22222222-2222-4222-8222-222222222222', false);

do $$
declare
    visible_count integer;
begin
    select count(*) into visible_count
    from public.organization_tasks
    where organization_id = '20000000-0000-4000-8000-000000000001'
      and status = 'completed';

    if visible_count <> 0 then
        raise exception 'tenant B can read tenant A task results';
    end if;
end;
$$;

-- Worker coordination secrets remain unavailable to authenticated customers.
do $$
declare
    claim_value uuid;
begin
    begin
        select claim_token into claim_value
        from public.organization_tasks
        limit 1;
        raise exception 'customer unexpectedly read worker claim token';
    exception
        when insufficient_privilege then null;
    end;
end;
$$;

reset role;
select 'tenant task result RLS checks passed' as result;
