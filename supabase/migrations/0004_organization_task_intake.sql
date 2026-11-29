-- Tenant-scoped task intake records.
-- This migration stores requests only; it does not execute or enqueue agent work.

begin;

create table if not exists public.organization_tasks (
    id uuid primary key default gen_random_uuid(),
    organization_id uuid not null references public.organizations(id) on delete cascade,
    created_by uuid not null default auth.uid() references auth.users(id) on delete restrict,
    title text not null check (char_length(btrim(title)) between 3 and 160),
    description text not null check (char_length(btrim(description)) between 10 and 12000),
    requested_departments text[] not null default '{}',
    status text not null default 'submitted'
        check (status in ('submitted', 'queued', 'running', 'completed', 'failed', 'cancelled')),
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    constraint organization_tasks_departments_valid check (
        requested_departments <@ array[
            'media', 'tenders', 'finance', 'business',
            'pentester', 'technical', 'audit'
        ]::text[]
    )
);

create index if not exists organization_tasks_org_created_idx
    on public.organization_tasks (organization_id, created_at desc);

create index if not exists organization_tasks_creator_created_idx
    on public.organization_tasks (created_by, created_at desc);

alter table public.organization_tasks enable row level security;

revoke all on public.organization_tasks from anon, authenticated;
grant select, insert on public.organization_tasks to authenticated;

drop policy if exists organization_tasks_select_member on public.organization_tasks;
create policy organization_tasks_select_member
    on public.organization_tasks
    for select
    to authenticated
    using (app_private.is_organization_member(organization_id));

drop policy if exists organization_tasks_insert_member on public.organization_tasks;
create policy organization_tasks_insert_member
    on public.organization_tasks
    for insert
    to authenticated
    with check (
        created_by = (select auth.uid())
        and app_private.is_organization_member(organization_id)
    );

-- No UPDATE or DELETE grants/policies are provided. Task status transitions
-- must later be performed by a trusted worker through a narrow audited API.

commit;
