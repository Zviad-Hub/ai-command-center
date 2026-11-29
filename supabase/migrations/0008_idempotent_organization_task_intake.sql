-- Idempotent tenant task intake.
-- A caller can create one task per key; retries return the original task.
begin;

alter table public.organization_tasks
    add column if not exists idempotency_key text
        check (idempotency_key is null or idempotency_key ~ '^[A-Za-z0-9._:-]{16,128}$');

create unique index if not exists organization_tasks_idempotency_idx
    on public.organization_tasks (organization_id, created_by, idempotency_key)
    where idempotency_key is not null;

-- Customer clients must create tasks through the authorization-checked RPC.
revoke insert on public.organization_tasks from authenticated;

create or replace function public.create_organization_task(
    p_organization_id uuid,
    p_title text,
    p_description text,
    p_requested_departments text[],
    p_idempotency_key text
)
returns table (
    id uuid, organization_id uuid, title text, requested_departments text[],
    status text, created_at timestamptz, replayed boolean
)
language plpgsql
security definer
set search_path = pg_catalog, public
as $$
declare
    caller_id uuid := auth.uid();
    task_row public.organization_tasks%rowtype;
    was_replayed boolean := false;
begin
    if caller_id is null then
        raise exception 'authentication required' using errcode = '42501';
    end if;
    if p_organization_id is null
       or not app_private.is_organization_member(p_organization_id) then
        raise exception 'organization membership required' using errcode = '42501';
    end if;
    if p_idempotency_key is null
       or p_idempotency_key !~ '^[A-Za-z0-9._:-]{16,128}$' then
        raise exception 'invalid idempotency key' using errcode = '22023';
    end if;
    if p_title is null or char_length(btrim(p_title)) not between 3 and 160
       or p_description is null or char_length(btrim(p_description)) not between 10 and 12000 then
        raise exception 'invalid task content' using errcode = '22023';
    end if;
    if p_requested_departments is null then p_requested_departments := '{}'::text[]; end if;
    if cardinality(p_requested_departments) <> (
        select count(distinct d.department) from unnest(p_requested_departments) as d(department)
    ) then
        raise exception 'duplicate departments are not allowed' using errcode = '22023';
    end if;

    insert into public.organization_tasks (
        organization_id, created_by, title, description, requested_departments, idempotency_key
    ) values (
        p_organization_id, caller_id, btrim(p_title), btrim(p_description),
        p_requested_departments, p_idempotency_key
    )
    on conflict (organization_id, created_by, idempotency_key)
        where idempotency_key is not null
        do nothing
    returning * into task_row;

    if not found then
        select task.* into task_row
          from public.organization_tasks as task
         where task.organization_id = p_organization_id
           and task.created_by = caller_id
           and task.idempotency_key = p_idempotency_key
         for update;
        if not found then
            raise exception 'idempotent task could not be recovered';
        end if;
        if task_row.title <> btrim(p_title)
           or task_row.description <> btrim(p_description)
           or task_row.requested_departments <> p_requested_departments then
            raise exception 'idempotency key was reused with different task content'
                using errcode = '22023';
        end if;
        was_replayed := true;
    end if;

    return query
    select task_row.id, task_row.organization_id, task_row.title,
           task_row.requested_departments, task_row.status, task_row.created_at,
           was_replayed;
end;
$$;

revoke all on function public.create_organization_task(uuid, text, text, text[], text)
    from public, anon;
grant execute on function public.create_organization_task(uuid, text, text, text[], text)
    to authenticated;

commit;
