-- Durable, tenant-scoped task queue primitives.
-- Customer roles can read task metadata but cannot mutate queue state or read outputs.
begin;

alter table public.organization_tasks
    add column if not exists attempt_count integer not null default 0
        check (attempt_count >= 0),
    add column if not exists max_attempts integer not null default 3
        check (max_attempts between 1 and 10),
    add column if not exists claim_token uuid,
    add column if not exists lease_expires_at timestamptz,
    add column if not exists next_attempt_at timestamptz not null default now(),
    add column if not exists result jsonb,
    add column if not exists error_code text
        check (error_code is null or error_code ~ '^[A-Z0-9_]{1,100}$');

create index if not exists organization_tasks_queue_idx
    on public.organization_tasks (next_attempt_at, created_at)
    where status in ('submitted', 'queued', 'running');

-- Do not expose execution outputs or worker coordination fields to customer JWTs.
revoke select on public.organization_tasks from authenticated;
grant select (
    id, organization_id, created_by, title, description,
    requested_departments, status, created_at, updated_at
) on public.organization_tasks to authenticated;

create or replace function public.claim_next_organization_task(
    p_lease_seconds integer default 300
)
returns setof public.organization_tasks
language plpgsql
security definer
set search_path = pg_catalog, public
as $$
begin
    if p_lease_seconds is null or p_lease_seconds < 30 or p_lease_seconds > 3600 then
        raise exception 'invalid lease duration' using errcode = '22023';
    end if;

    -- A crashed worker must not leave an exhausted task running forever.
    update public.organization_tasks
       set status = 'failed',
           error_code = 'WORKER_LEASE_EXPIRED',
           claim_token = null,
           lease_expires_at = null,
           updated_at = now()
     where status = 'running'
       and lease_expires_at < now()
       and attempt_count >= max_attempts;

    return query
    with candidate as (
        select t.id
        from public.organization_tasks as t
        where (
            t.status in ('submitted', 'queued')
            or (t.status = 'running' and t.lease_expires_at < now())
        )
          and t.next_attempt_at <= now()
          and t.attempt_count < t.max_attempts
        order by t.created_at asc
        for update skip locked
        limit 1
    )
    update public.organization_tasks as task
       set status = 'running',
           attempt_count = task.attempt_count + 1,
           claim_token = gen_random_uuid(),
           lease_expires_at = now() + make_interval(secs => p_lease_seconds),
           updated_at = now(),
           error_code = null
      from candidate
     where task.id = candidate.id
    returning task.*;
end;
$$;

create or replace function public.finish_organization_task(
    p_task_id uuid,
    p_claim_token uuid,
    p_success boolean,
    p_result jsonb default null,
    p_error_code text default null,
    p_retry_delay_seconds integer default 30
)
returns text
language plpgsql
security definer
set search_path = pg_catalog, public
as $$
declare
    task_row public.organization_tasks%rowtype;
    next_status text;
begin
    if p_retry_delay_seconds is null or p_retry_delay_seconds < 1 or p_retry_delay_seconds > 3600 then
        raise exception 'invalid retry delay' using errcode = '22023';
    end if;
    if p_success and (p_result is null or jsonb_typeof(p_result) <> 'object'
                      or pg_column_size(p_result) > 1048576) then
        raise exception 'invalid task result' using errcode = '22023';
    end if;
    if not p_success and (p_error_code is null
                          or p_error_code !~ '^[A-Z0-9_]{1,100}$') then
        raise exception 'invalid task error code' using errcode = '22023';
    end if;

    select * into task_row
      from public.organization_tasks
     where id = p_task_id
       and status = 'running'
       and claim_token = p_claim_token
       and lease_expires_at > now()
     for update;

    if not found then
        return 'STALE_CLAIM';
    end if;

    if p_success then
        next_status := 'completed';
    elsif task_row.attempt_count < task_row.max_attempts then
        next_status := 'queued';
    else
        next_status := 'failed';
    end if;

    update public.organization_tasks
       set status = next_status,
           result = case when p_success then p_result else null end,
           error_code = case when p_success then null else p_error_code end,
           next_attempt_at = case
               when next_status = 'queued'
               then now() + make_interval(secs => p_retry_delay_seconds)
               else next_attempt_at
           end,
           claim_token = null,
           lease_expires_at = null,
           updated_at = now()
     where id = p_task_id;

    return next_status;
end;
$$;

revoke all on function public.claim_next_organization_task(integer) from public, anon, authenticated;
revoke all on function public.finish_organization_task(uuid, uuid, boolean, jsonb, text, integer) from public, anon, authenticated;
grant execute on function public.claim_next_organization_task(integer) to service_role;
grant execute on function public.finish_organization_task(uuid, uuid, boolean, jsonb, text, integer) to service_role;

commit;
