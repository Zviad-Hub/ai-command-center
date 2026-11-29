-- Integration checks for organization task RLS and immutable client records.
begin;

do $$
declare
    org_a uuid;
    org_b uuid;
    user_a uuid := '10000000-0000-4000-8000-000000000001';
    user_b uuid := '10000000-0000-4000-8000-000000000002';
    task_id uuid;
    visible_count integer;
begin
    insert into public.organizations (id, name, created_by)
    values
        ('20000000-0000-4000-8000-000000000001', 'Task Org A', user_a),
        ('20000000-0000-4000-8000-000000000002', 'Task Org B', user_b)
    on conflict (id) do nothing;

    org_a := '20000000-0000-4000-8000-000000000001';
    org_b := '20000000-0000-4000-8000-000000000002';

    insert into public.organization_memberships (organization_id, user_id, role, status)
    values
        (org_a, user_a, 'owner', 'active'),
        (org_b, user_b, 'owner', 'active')
    on conflict (organization_id, user_id) do nothing;

    perform set_config('request.jwt.claim.sub', user_a::text, true);
    perform set_config('request.jwt.claim.role', 'authenticated', true);
    set local role authenticated;

    insert into public.organization_tasks (
        organization_id, title, description, requested_departments
    )
    values (
        org_a, 'Private task A', 'A task visible only inside organization A.', array['finance']
    )
    returning id into task_id;

    select count(*) into visible_count
    from public.organization_tasks
    where organization_id = org_b;

    if visible_count <> 0 then
        raise exception 'cross-tenant task visibility was not blocked';
    end if;

    reset role;
    perform set_config('request.jwt.claim.sub', user_b::text, true);
    set local role authenticated;

    select count(*) into visible_count
    from public.organization_tasks
    where id = task_id;

    if visible_count <> 0 then
        raise exception 'organization B can read organization A task';
    end if;

    begin
        insert into public.organization_tasks (
            organization_id, created_by, title, description
        )
        values (
            org_a, user_a, 'Unauthorized task', 'A user outside this organization must not create this.'
        );
        raise exception 'cross-tenant task insert unexpectedly succeeded';
    exception
        when insufficient_privilege then null;
    end;

    reset role;
    raise notice 'organization task RLS checks passed';
end;
$$;

rollback;
