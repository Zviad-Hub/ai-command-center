-- Core multi-tenant identity tables for Supabase PostgreSQL.
-- Customer-facing requests must use the authenticated user's JWT.
-- No service-role key belongs in a browser or customer-facing process.

begin;

create schema if not exists app_private;
revoke all on schema app_private from public, anon, authenticated;

create table if not exists public.organizations (
    id uuid primary key default gen_random_uuid(),
    name text not null check (char_length(btrim(name)) between 2 and 120),
    created_by uuid not null references auth.users(id) on delete restrict,
    created_at timestamptz not null default now()
);

create table if not exists public.organization_memberships (
    organization_id uuid not null references public.organizations(id) on delete cascade,
    user_id uuid not null references auth.users(id) on delete cascade,
    role text not null check (role in ('owner', 'admin', 'member')),
    status text not null default 'active' check (status in ('active', 'suspended')),
    created_at timestamptz not null default now(),
    primary key (organization_id, user_id)
);

create index if not exists organization_memberships_user_idx
    on public.organization_memberships (user_id, status, organization_id);

alter table public.organizations enable row level security;
alter table public.organization_memberships enable row level security;

-- These SECURITY DEFINER helpers avoid recursive membership-table RLS checks.
-- The function owner must be a trusted migration role that owns the tables.
create or replace function app_private.is_organization_member(target_organization_id uuid)
returns boolean
language sql
stable
security definer
set search_path = ''
as $$
    select exists (
        select 1
        from public.organization_memberships as membership
        where membership.organization_id = target_organization_id
          and membership.user_id = (select auth.uid())
          and membership.status = 'active'
    );
$$;

create or replace function app_private.is_organization_admin(target_organization_id uuid)
returns boolean
language sql
stable
security definer
set search_path = ''
as $$
    select exists (
        select 1
        from public.organization_memberships as membership
        where membership.organization_id = target_organization_id
          and membership.user_id = (select auth.uid())
          and membership.status = 'active'
          and membership.role in ('owner', 'admin')
    );
$$;

revoke all on function app_private.is_organization_member(uuid) from public, anon;
revoke all on function app_private.is_organization_admin(uuid) from public, anon;
grant usage on schema app_private to authenticated;
grant execute on function app_private.is_organization_member(uuid) to authenticated;
grant execute on function app_private.is_organization_admin(uuid) to authenticated;

-- Organization creation and owner membership happen atomically. Clients cannot
-- choose created_by, the owner user_id, or an initial elevated role.
create or replace function app_private.create_organization(organization_name text)
returns uuid
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
    caller_id uuid := (select auth.uid());
    new_organization_id uuid;
    normalized_name text := btrim(organization_name);
begin
    if caller_id is null then
        raise exception 'authentication required' using errcode = '28000';
    end if;

    if normalized_name is null or char_length(normalized_name) not between 2 and 120 then
        raise exception 'organization name must be between 2 and 120 characters'
            using errcode = '22023';
    end if;

    insert into public.organizations (name, created_by)
    values (normalized_name, caller_id)
    returning id into new_organization_id;

    insert into public.organization_memberships
        (organization_id, user_id, role, status)
    values
        (new_organization_id, caller_id, 'owner', 'active');

    return new_organization_id;
end;
$$;

revoke all on function app_private.create_organization(text) from public, anon;
grant execute on function app_private.create_organization(text) to authenticated;

-- Read-only direct access. Membership/role mutations must be added later as
-- audited server-side RPCs with explicit authorization and invitation flows.
revoke all on public.organizations from anon, authenticated;
revoke all on public.organization_memberships from anon, authenticated;
grant select on public.organizations to authenticated;
grant select on public.organization_memberships to authenticated;

drop policy if exists organizations_select_member on public.organizations;
create policy organizations_select_member
    on public.organizations
    for select
    to authenticated
    using (app_private.is_organization_member(id));

drop policy if exists memberships_select_self_or_admin on public.organization_memberships;
create policy memberships_select_self_or_admin
    on public.organization_memberships
    for select
    to authenticated
    using (
        user_id = (select auth.uid())
        or app_private.is_organization_admin(organization_id)
    );

commit;
