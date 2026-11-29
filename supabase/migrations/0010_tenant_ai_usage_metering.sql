-- Tenant-isolated, idempotent AI provider token usage ledger.
begin;

create table if not exists public.organization_task_usage_events (
    id uuid primary key default gen_random_uuid(),
    event_id uuid not null,
    organization_id uuid not null references public.organizations(id) on delete cascade,
    task_id uuid not null references public.organization_tasks(id) on delete cascade,
    provider text not null check (provider ~ '^[a-z0-9_-]{1,40}
    prompt_tokens bigint not null check (prompt_tokens >= 0),
    completion_tokens bigint not null check (completion_tokens >= 0),
    total_tokens bigint not null check (total_tokens >= 0),
    request_id text check (request_id is null or char_length(request_id) <= 160),
    created_at timestamptz not null default now(),
    constraint organization_task_usage_event_unique unique (task_id, event_id),
    constraint organization_task_usage_total_valid check (total_tokens >= prompt_tokens + completion_tokens)
);

create index if not exists organization_task_usage_org_created_idx
    on public.organization_task_usage_events (organization_id, created_at desc);
create index if not exists organization_task_usage_task_idx
    on public.organization_task_usage_events (task_id, created_at);

alter table public.organization_task_usage_events enable row level security;
revoke all on public.organization_task_usage_events from public, anon, authenticated;
grant select on public.organization_task_usage_events to authenticated;

drop policy if exists organization_task_usage_select_member on public.organization_task_usage_events;
create policy organization_task_usage_select_member
    on public.organization_task_usage_events
    for select to authenticated
    using (app_private.is_organization_member(organization_id));

create or replace function public.record_organization_task_usage(
    p_organization_id uuid,
    p_task_id uuid,
    p_events jsonb
)
returns integer
language plpgsql
security definer
set search_path = pg_catalog, public
as $$
declare
    inserted_count integer := 0;
    event_count integer := 0;
begin
    if p_organization_id is null or p_task_id is null
       or p_events is null or jsonb_typeof(p_events) <> 'array'
       or pg_column_size(p_events) > 1048576 then
        raise exception 'invalid usage payload' using errcode = '22023';
    end if;
    select jsonb_array_length(p_events) into event_count;
    if event_count > 500 then
        raise exception 'too many usage events' using errcode = '22023';
    end if;
    if not exists (
        select 1 from public.organization_tasks as task
        where task.id = p_task_id and task.organization_id = p_organization_id
    ) then
        raise exception 'task organization mismatch' using errcode = '22023';
    end if;

    insert into public.organization_task_usage_events (
        event_id, organization_id, task_id, provider, model, agent,
        prompt_tokens, completion_tokens, total_tokens, request_id
    )
    select
        event.event_id, p_organization_id, p_task_id,
        lower(event.provider), event.model, lower(event.agent),
        event.prompt_tokens, event.completion_tokens, event.total_tokens, event.request_id
    from jsonb_to_recordset(p_events) as event(
        event_id uuid, provider text, model text, agent text,
        prompt_tokens bigint, completion_tokens bigint, total_tokens bigint, request_id text
    )
    on conflict (task_id, event_id) do nothing;

    get diagnostics inserted_count = row_count;
    return inserted_count;
end;
$$;

revoke all on function public.record_organization_task_usage(uuid, uuid, jsonb)
    from public, anon, authenticated;
grant execute on function public.record_organization_task_usage(uuid, uuid, jsonb)
    to service_role;

commit;
),
    model text not null check (char_length(model) between 1 and 120),
    agent text not null default 'agent' check (agent ~ '^[a-z0-9_-]{1,80}
    prompt_tokens bigint not null check (prompt_tokens >= 0),
    completion_tokens bigint not null check (completion_tokens >= 0),
    total_tokens bigint not null check (total_tokens >= 0),
    request_id text check (request_id is null or char_length(request_id) <= 160),
    created_at timestamptz not null default now(),
    constraint organization_task_usage_event_unique unique (task_id, event_id),
    constraint organization_task_usage_total_valid check (total_tokens >= prompt_tokens + completion_tokens)
);

create index if not exists organization_task_usage_org_created_idx
    on public.organization_task_usage_events (organization_id, created_at desc);
create index if not exists organization_task_usage_task_idx
    on public.organization_task_usage_events (task_id, created_at);

alter table public.organization_task_usage_events enable row level security;
revoke all on public.organization_task_usage_events from public, anon, authenticated;
grant select on public.organization_task_usage_events to authenticated;

drop policy if exists organization_task_usage_select_member on public.organization_task_usage_events;
create policy organization_task_usage_select_member
    on public.organization_task_usage_events
    for select to authenticated
    using (app_private.is_organization_member(organization_id));

create or replace function public.record_organization_task_usage(
    p_organization_id uuid,
    p_task_id uuid,
    p_events jsonb
)
returns integer
language plpgsql
security definer
set search_path = pg_catalog, public
as $$
declare
    inserted_count integer := 0;
    event_count integer := 0;
begin
    if p_organization_id is null or p_task_id is null
       or p_events is null or jsonb_typeof(p_events) <> 'array'
       or pg_column_size(p_events) > 1048576 then
        raise exception 'invalid usage payload' using errcode = '22023';
    end if;
    select jsonb_array_length(p_events) into event_count;
    if event_count > 500 then
        raise exception 'too many usage events' using errcode = '22023';
    end if;
    if not exists (
        select 1 from public.organization_tasks as task
        where task.id = p_task_id and task.organization_id = p_organization_id
    ) then
        raise exception 'task organization mismatch' using errcode = '22023';
    end if;

    insert into public.organization_task_usage_events (
        event_id, organization_id, task_id, provider, model,
        prompt_tokens, completion_tokens, total_tokens, request_id
    )
    select
        event.event_id, p_organization_id, p_task_id,
        lower(event.provider), event.model,
        event.prompt_tokens, event.completion_tokens, event.total_tokens, event.request_id
    from jsonb_to_recordset(p_events) as event(
        event_id uuid, provider text, model text,
        prompt_tokens bigint, completion_tokens bigint, total_tokens bigint, request_id text
    )
    on conflict (task_id, event_id) do nothing;

    get diagnostics inserted_count = row_count;
    return inserted_count;
end;
$$;

revoke all on function public.record_organization_task_usage(uuid, uuid, jsonb)
    from public, anon, authenticated;
grant execute on function public.record_organization_task_usage(uuid, uuid, jsonb)
    to service_role;

commit;
),
    prompt_tokens bigint not null check (prompt_tokens >= 0),
    completion_tokens bigint not null check (completion_tokens >= 0),
    total_tokens bigint not null check (total_tokens >= 0),
    request_id text check (request_id is null or char_length(request_id) <= 160),
    created_at timestamptz not null default now(),
    constraint organization_task_usage_event_unique unique (task_id, event_id),
    constraint organization_task_usage_total_valid check (total_tokens >= prompt_tokens + completion_tokens)
);

create index if not exists organization_task_usage_org_created_idx
    on public.organization_task_usage_events (organization_id, created_at desc);
create index if not exists organization_task_usage_task_idx
    on public.organization_task_usage_events (task_id, created_at);

alter table public.organization_task_usage_events enable row level security;
revoke all on public.organization_task_usage_events from public, anon, authenticated;
grant select on public.organization_task_usage_events to authenticated;

drop policy if exists organization_task_usage_select_member on public.organization_task_usage_events;
create policy organization_task_usage_select_member
    on public.organization_task_usage_events
    for select to authenticated
    using (app_private.is_organization_member(organization_id));

create or replace function public.record_organization_task_usage(
    p_organization_id uuid,
    p_task_id uuid,
    p_events jsonb
)
returns integer
language plpgsql
security definer
set search_path = pg_catalog, public
as $$
declare
    inserted_count integer := 0;
    event_count integer := 0;
begin
    if p_organization_id is null or p_task_id is null
       or p_events is null or jsonb_typeof(p_events) <> 'array'
       or pg_column_size(p_events) > 1048576 then
        raise exception 'invalid usage payload' using errcode = '22023';
    end if;
    select jsonb_array_length(p_events) into event_count;
    if event_count > 500 then
        raise exception 'too many usage events' using errcode = '22023';
    end if;
    if not exists (
        select 1 from public.organization_tasks as task
        where task.id = p_task_id and task.organization_id = p_organization_id
    ) then
        raise exception 'task organization mismatch' using errcode = '22023';
    end if;

    insert into public.organization_task_usage_events (
        event_id, organization_id, task_id, provider, model,
        prompt_tokens, completion_tokens, total_tokens, request_id
    )
    select
        event.event_id, p_organization_id, p_task_id,
        lower(event.provider), event.model,
        event.prompt_tokens, event.completion_tokens, event.total_tokens, event.request_id
    from jsonb_to_recordset(p_events) as event(
        event_id uuid, provider text, model text,
        prompt_tokens bigint, completion_tokens bigint, total_tokens bigint, request_id text
    )
    on conflict (task_id, event_id) do nothing;

    get diagnostics inserted_count = row_count;
    return inserted_count;
end;
$$;

revoke all on function public.record_organization_task_usage(uuid, uuid, jsonb)
    from public, anon, authenticated;
grant execute on function public.record_organization_task_usage(uuid, uuid, jsonb)
    to service_role;

commit;
