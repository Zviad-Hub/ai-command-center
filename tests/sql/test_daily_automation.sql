\set ON_ERROR_STOP on

reset role;
create temporary table daily_test_org (id uuid);
grant select, insert on daily_test_org to authenticated, service_role;
insert into auth.users (id) values
    ('44444444-4444-4444-8444-444444444444')
on conflict (id) do nothing;

set role authenticated;
select set_config('request.jwt.claim.sub', '44444444-4444-4444-8444-444444444444', false);
insert into daily_test_org
select public.create_organization('Daily Report Test Organization');

insert into public.organization_member_preferences (
    organization_id, user_id, interested_departments,
    notifications_enabled, daily_reports_enabled
)
select id, '44444444-4444-4444-8444-444444444444',
       array['media','tenders','pentester']::text[], true, true
from daily_test_org
on conflict (organization_id, user_id) do update
set interested_departments = excluded.interested_departments,
    daily_reports_enabled = true;

reset role;
grant select on public.organization_tasks to service_role;
set role service_role;

do $$
declare
    scheduled_count integer;
    created_id uuid;
    selected text[];
    result_count integer;
begin
    select count(*) into result_count
    from public.enqueue_daily_organization_reports('2026-12-07 04:00:00+00');

    if result_count <> 1 then
        raise exception 'expected exactly one daily report scheduling result, got %', result_count;
    end if;

    select task.id, task.requested_departments
      into created_id, selected
      from public.organization_tasks as task
     where task.organization_id = (select id from daily_test_org)
       and task.created_by = '44444444-4444-4444-8444-444444444444'
       and task.idempotency_key = 'daily:2026-12-07:44444444-4444-4444-8444-444444444444';

    if created_id is null then
        raise exception 'daily task was not inserted';
    end if;
    if selected <> array['media','tenders']::text[] then
        raise exception 'daily task included unauthorized unattended department set: %', selected;
    end if;

    select count(*) into scheduled_count
      from public.enqueue_daily_organization_reports('2026-12-07 04:05:00+00')
     where outcome = 'ALREADY_ENQUEUED';

    if scheduled_count <> 1 then
        raise exception 'scheduler did not deduplicate repeated daily run';
    end if;
end;
$$;

reset role;
select 'tenant daily report scheduling checks passed' as result;
