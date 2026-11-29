-- Allow a live worker to extend its own task lease without changing ownership.
-- Expired or replaced claims can never be revived by this RPC.
begin;

create or replace function public.renew_organization_task_lease(
    p_task_id uuid,
    p_claim_token uuid,
    p_lease_seconds integer default 300
)
returns text
language plpgsql
security definer
set search_path = pg_catalog, public
as $$
begin
    if p_lease_seconds is null or p_lease_seconds < 30 or p_lease_seconds > 3600 then
        raise exception 'invalid lease duration' using errcode = '22023';
    end if;

    update public.organization_tasks
       set lease_expires_at = now() + make_interval(secs => p_lease_seconds),
           updated_at = now()
     where id = p_task_id
       and status = 'running'
       and claim_token = p_claim_token
       and lease_expires_at > now();

    if found then
        return 'renewed';
    end if;

    return 'STALE_CLAIM';
end;
$$;

revoke all on function public.renew_organization_task_lease(uuid, uuid, integer)
    from public, anon, authenticated;
grant execute on function public.renew_organization_task_lease(uuid, uuid, integer)
    to service_role;

commit;
