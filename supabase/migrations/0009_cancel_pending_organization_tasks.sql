-- Allow task creators and organization admins to cancel work before a worker claims it.
-- Running tasks are deliberately not cancelled because agent execution is not cooperative yet.
begin;

create or replace function public.cancel_organization_task(
    p_organization_id uuid,
    p_task_id uuid
)
returns text
language plpgsql
security definer
set search_path = pg_catalog, public
as $$
declare
    caller_id uuid := auth.uid();
    task_row public.organization_tasks%rowtype;
begin
    if caller_id is null then
        raise exception 'authentication required' using errcode = '42501';
    end if;
    if p_organization_id is null
       or not app_private.is_organization_member(p_organization_id) then
        raise exception 'organization membership required' using errcode = '42501';
    end if;

    select task.* into task_row
      from public.organization_tasks as task
     where task.id = p_task_id
       and task.organization_id = p_organization_id
     for update;
    if not found then
        return 'NOT_FOUND';
    end if;

    if task_row.created_by <> caller_id
       and not app_private.is_organization_admin(p_organization_id) then
        raise exception 'task cancellation is not permitted' using errcode = '42501';
    end if;

    if task_row.status = 'cancelled' then
        return 'ALREADY_CANCELLED';
    end if;
    if task_row.status in ('running', 'completed', 'failed') then
        if task_row.status = 'running' then return 'ALREADY_RUNNING'; end if;
        return 'ALREADY_FINISHED';
    end if;
    if task_row.status not in ('submitted', 'queued') then
        return 'ALREADY_FINISHED';
    end if;

    update public.organization_tasks
       set status = 'cancelled',
           claim_token = null,
           lease_expires_at = null,
           error_code = null,
           updated_at = now()
     where id = p_task_id
       and organization_id = p_organization_id;

    return 'cancelled';
end;
$$;

revoke all on function public.cancel_organization_task(uuid, uuid)
    from public, anon;
grant execute on function public.cancel_organization_task(uuid, uuid)
    to authenticated;

commit;
