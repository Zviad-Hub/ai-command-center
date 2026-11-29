-- Server-authorized organization membership administration.
-- Client roles can never write membership rows directly.

begin;

create or replace function app_private.update_organization_member_role(
    target_organization_id uuid,
    target_user_id uuid,
    new_role text
)
returns void
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
    caller_id uuid := (select auth.uid());
    caller_role text;
    existing_role text;
begin
    if caller_id is null then
        raise exception 'authentication required' using errcode = '28000';
    end if;

    select membership.role into caller_role
    from public.organization_memberships as membership
    where membership.organization_id = target_organization_id
      and membership.user_id = caller_id
      and membership.status = 'active'
    for update;

    if caller_role is distinct from 'owner' then
        raise exception 'only the organization owner may change member roles'
            using errcode = '42501';
    end if;

    if new_role is null or new_role not in ('admin', 'member') then
        raise exception 'role must be admin or member' using errcode = '22023';
    end if;

    select membership.role into existing_role
    from public.organization_memberships as membership
    where membership.organization_id = target_organization_id
      and membership.user_id = target_user_id
      and membership.status = 'active'
    for update;

    if existing_role is null then
        raise exception 'active organization member not found' using errcode = 'P0002';
    end if;

    if existing_role = 'owner' then
        raise exception 'owner role cannot be changed through this operation'
            using errcode = '42501';
    end if;

    update public.organization_memberships
    set role = new_role
    where organization_id = target_organization_id
      and user_id = target_user_id;
end;
$$;

create or replace function app_private.remove_organization_member(
    target_organization_id uuid,
    target_user_id uuid
)
returns void
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
    caller_id uuid := (select auth.uid());
    caller_role text;
    existing_role text;
begin
    if caller_id is null then
        raise exception 'authentication required' using errcode = '28000';
    end if;

    select membership.role into caller_role
    from public.organization_memberships as membership
    where membership.organization_id = target_organization_id
      and membership.user_id = caller_id
      and membership.status = 'active'
    for update;

    if caller_role is null or caller_role not in ('owner', 'admin') then
        raise exception 'organization administrator permission required'
            using errcode = '42501';
    end if;

    if target_user_id = caller_id then
        raise exception 'members cannot remove themselves through this operation'
            using errcode = '42501';
    end if;

    select membership.role into existing_role
    from public.organization_memberships as membership
    where membership.organization_id = target_organization_id
      and membership.user_id = target_user_id
      and membership.status = 'active'
    for update;

    if existing_role is null then
        raise exception 'active organization member not found' using errcode = 'P0002';
    end if;

    if existing_role = 'owner' then
        raise exception 'organization owner cannot be removed'
            using errcode = '42501';
    end if;

    if existing_role = 'admin' and caller_role <> 'owner' then
        raise exception 'only the owner may remove an administrator'
            using errcode = '42501';
    end if;

    delete from public.organization_memberships
    where organization_id = target_organization_id
      and user_id = target_user_id;
end;
$$;

revoke all on function app_private.update_organization_member_role(uuid, uuid, text) from public, anon;
revoke all on function app_private.remove_organization_member(uuid, uuid) from public, anon;
grant execute on function app_private.update_organization_member_role(uuid, uuid, text) to authenticated;
grant execute on function app_private.remove_organization_member(uuid, uuid) to authenticated;

create or replace function public.update_organization_member_role(
    target_organization_id uuid,
    target_user_id uuid,
    new_role text
)
returns void
language sql
volatile
security invoker
set search_path = ''
as $$
    select app_private.update_organization_member_role(
        target_organization_id,
        target_user_id,
        new_role
    );
$$;

create or replace function public.remove_organization_member(
    target_organization_id uuid,
    target_user_id uuid
)
returns void
language sql
volatile
security invoker
set search_path = ''
as $$
    select app_private.remove_organization_member(
        target_organization_id,
        target_user_id
    );
$$;

revoke all on function public.update_organization_member_role(uuid, uuid, text) from public, anon;
revoke all on function public.remove_organization_member(uuid, uuid) from public, anon;
grant execute on function public.update_organization_member_role(uuid, uuid, text) to authenticated;
grant execute on function public.remove_organization_member(uuid, uuid) to authenticated;

commit;
