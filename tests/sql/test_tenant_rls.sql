\set ON_ERROR_STOP on

insert into auth.users (id) values
    ('11111111-1111-4111-8111-111111111111'),
    ('22222222-2222-4222-8222-222222222222'),
    ('33333333-3333-4333-8333-333333333333');

set role authenticated;
select set_config('request.jwt.claim.sub', '11111111-1111-4111-8111-111111111111', false);
select public.create_organization('Tenant Alpha') as alpha_id \gset
select set_config('test.alpha_id', :'alpha_id', false);

-- A different authenticated user must not see the first tenant or its membership.
select set_config('request.jwt.claim.sub', '22222222-2222-4222-8222-222222222222', false);
do $$
begin
    if (select count(*) from public.organizations) <> 0 then
        raise exception 'cross-tenant organization read was not blocked';
    end if;
    if (select count(*) from public.organization_memberships) <> 0 then
        raise exception 'cross-tenant membership read was not blocked';
    end if;
end;
$$;

select public.create_organization('Tenant Beta') as beta_id \gset

-- Seed a third user as a member using the privileged test fixture, not a client API.
reset role;
insert into public.organization_memberships (organization_id, user_id, role, status)
values (:'alpha_id', '33333333-3333-4333-8333-333333333333', 'member', 'active');

-- Only the Alpha owner may change roles.
set role authenticated;
select set_config('request.jwt.claim.sub', '22222222-2222-4222-8222-222222222222', false);
do $$
begin
    begin
        perform public.update_organization_member_role(
            current_setting('test.alpha_id')::uuid,
            '33333333-3333-4333-8333-333333333333',
            'admin'
        );
        raise exception 'non-owner role change unexpectedly succeeded';
    exception
        when insufficient_privilege then null;
    end;
end;
$$;

select set_config('request.jwt.claim.sub', '11111111-1111-4111-8111-111111111111', false);
select public.update_organization_member_role(
    :'alpha_id'::uuid,
    '33333333-3333-4333-8333-333333333333',
    'admin'
);

-- An administrator cannot promote or demote anyone; owner remains the only role manager.
select set_config('request.jwt.claim.sub', '33333333-3333-4333-8333-333333333333', false);
do $$
begin
    begin
        perform public.update_organization_member_role(
            current_setting('test.alpha_id')::uuid,
            '33333333-3333-4333-8333-333333333333',
            'member'
        );
        raise exception 'administrator role change unexpectedly succeeded';
    exception
        when insufficient_privilege then null;
    end;
end;
$$;

-- The owner can demote and remove an administrator.
select set_config('request.jwt.claim.sub', '11111111-1111-4111-8111-111111111111', false);
select public.update_organization_member_role(
    :'alpha_id'::uuid,
    '33333333-3333-4333-8333-333333333333',
    'member'
);
select public.remove_organization_member(
    :'alpha_id'::uuid,
    '33333333-3333-4333-8333-333333333333'
);

do $$
begin
    if (select count(*) from public.organizations) <> 1 then
        raise exception 'tenant Alpha can see another tenant organization';
    end if;
    if not exists (
        select 1 from public.organizations where name = 'Tenant Alpha'
    ) then
        raise exception 'tenant Alpha cannot read its own organization';
    end if;
    if (select count(*) from public.organization_memberships) <> 1 then
        raise exception 'tenant Alpha membership cleanup failed';
    end if;
    if not exists (
        select 1 from public.organization_memberships
        where role = 'owner'
          and user_id = auth.uid()
          and status = 'active'
    ) then
        raise exception 'owner membership was not preserved';
    end if;
    begin
        perform public.remove_organization_member(
            current_setting('test.alpha_id')::uuid,
            auth.uid()
        );
        raise exception 'owner removal unexpectedly succeeded';
    exception
        when insufficient_privilege then null;
    end;
end;
$$;

-- Authenticated users have SELECT only; direct client writes must be denied.
do $$
begin
    begin
        insert into public.organizations (name, created_by)
        values ('forbidden direct insert', auth.uid());
        raise exception 'direct organization insert unexpectedly succeeded';
    exception
        when insufficient_privilege then null;
    end;
end;
$$;

reset role;
select 'tenant RLS and membership administration checks passed' as result;
