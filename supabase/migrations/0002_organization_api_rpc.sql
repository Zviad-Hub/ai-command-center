-- Expose a narrow authenticated RPC for creating an organization.
-- The implementation remains in app_private and derives ownership from auth.uid().

begin;

create or replace function public.create_organization(organization_name text)
returns uuid
language sql
volatile
security invoker
set search_path = ''
as $$
    select app_private.create_organization(organization_name);
$$;

revoke all on function public.create_organization(text) from public, anon;
grant execute on function public.create_organization(text) to authenticated;

commit;
