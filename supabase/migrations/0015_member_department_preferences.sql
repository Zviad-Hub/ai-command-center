-- Per-user, per-organization department interests.
-- Scheduled reports are delivered only for explicitly selected interests.

begin;

create table if not exists public.organization_member_preferences (
    organization_id uuid not null references public.organizations(id) on delete cascade,
    user_id uuid not null references auth.users(id) on delete cascade,
    interested_departments text[] not null default '{}'::text[],
    notifications_enabled boolean not null default true,
    updated_at timestamptz not null default now(),
    primary key (organization_id, user_id),
    constraint organization_member_preferences_departments_check
      check (
        interested_departments <@ array[
          'media', 'tenders', 'finance', 'business',
          'pentester', 'technical', 'audit'
        ]::text[]
      )
);

create index if not exists organization_member_preferences_departments_gin
    on public.organization_member_preferences using gin (interested_departments);

alter table public.organization_member_preferences enable row level security;
revoke all on public.organization_member_preferences from anon, authenticated;
grant select, insert, update on public.organization_member_preferences to authenticated;

drop policy if exists organization_member_preferences_select_self
    on public.organization_member_preferences;
create policy organization_member_preferences_select_self
    on public.organization_member_preferences
    for select to authenticated
    using (
      user_id = (select auth.uid())
      and app_private.is_organization_member(organization_id)
    );

drop policy if exists organization_member_preferences_insert_self
    on public.organization_member_preferences;
create policy organization_member_preferences_insert_self
    on public.organization_member_preferences
    for insert to authenticated
    with check (
      user_id = (select auth.uid())
      and app_private.is_organization_member(organization_id)
    );

drop policy if exists organization_member_preferences_update_self
    on public.organization_member_preferences;
create policy organization_member_preferences_update_self
    on public.organization_member_preferences
    for update to authenticated
    using (
      user_id = (select auth.uid())
      and app_private.is_organization_member(organization_id)
    )
    with check (
      user_id = (select auth.uid())
      and app_private.is_organization_member(organization_id)
    );

commit;
