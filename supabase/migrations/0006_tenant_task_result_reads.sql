-- Tenant-authorized task result reads.
-- The existing organization membership RLS policy remains the access boundary.
begin;

grant select (result, error_code) on public.organization_tasks to authenticated;

commit;
