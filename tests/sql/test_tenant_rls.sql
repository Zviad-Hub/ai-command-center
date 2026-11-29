\set ON_ERROR_STOP on

insert into auth.users (id) values
    ('11111111-1111-4111-8111-111111111111'),
    ('22222222-2222-4222-8222-222222222222');

set role authenticated;
select set_config('request.jwt.claim.sub', '11111111-1111-4111-8111-111111111111', false);
select app_private.create_organization('Tenant Alpha') as alpha_id \gset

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

select app_private.create_organization('Tenant Beta') as beta_id \gset

-- Switch back: Alpha must see only its own organization and owner membership.
select set_config('request.jwt.claim.sub', '11111111-1111-4111-8111-111111111111', false);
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
        raise exception 'tenant Alpha can see another tenant membership';
    end if;
    if not exists (
        select 1 from public.organization_memberships
        where role = 'owner'
          and user_id = auth.uid()
          and status = 'active'
    ) then
        raise exception 'owner membership was not created for auth.uid()';
    end if;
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
select 'tenant RLS integration checks passed' as result;
