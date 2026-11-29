-- Stripe subscription webhook idempotency, stale-event protection and trusted synchronization.
begin;

alter table public.organization_subscriptions
    add column if not exists billing_event_created_at timestamptz;

create table if not exists public.stripe_webhook_events (
    event_id text primary key check (event_id ~ '^evt_[A-Za-z0-9]{8,200}$'),
    event_type text not null check (char_length(event_type) between 3 and 120),
    event_created_at timestamptz not null,
    payload_sha256 text not null check (payload_sha256 ~ '^[a-f0-9]{64}$'),
    organization_id uuid not null references public.organizations(id) on delete cascade,
    plan_code text not null references public.ai_subscription_plans(plan_code),
    subscription_status text not null
        check (subscription_status in ('active', 'trialing', 'past_due', 'canceled')),
    processed_at timestamptz not null default now()
);

alter table public.stripe_webhook_events enable row level security;
revoke all on public.stripe_webhook_events from public, anon, authenticated, service_role;

create or replace function public.apply_stripe_subscription_event(
    p_event_id text,
    p_event_type text,
    p_event_created_at timestamptz,
    p_payload_sha256 text,
    p_organization_id uuid,
    p_plan_code text,
    p_status text,
    p_customer_id text,
    p_subscription_id text,
    p_period_start timestamptz,
    p_period_end timestamptz
)
returns text
language plpgsql
security definer
set search_path = pg_catalog, public
as $$
declare
    existing_hash text;
    inserted_count integer;
    updated_count integer;
    subscription_row public.organization_subscriptions%rowtype;
begin
    if p_event_id is null or p_event_id !~ '^evt_[A-Za-z0-9]{8,200}$'
       or p_event_type is null
       or p_event_type not in (
           'checkout.session.completed',
           'customer.subscription.created',
           'customer.subscription.updated',
           'customer.subscription.deleted',
           'invoice.paid',
           'invoice.payment_failed'
       )
       or p_event_created_at is null
       or p_payload_sha256 is null or p_payload_sha256 !~ '^[a-f0-9]{64}$'
       or p_organization_id is null
       or p_plan_code is null
       or p_plan_code not in ('starter', 'pro', 'business')
       or p_status is null
       or p_status not in ('active', 'trialing', 'past_due', 'canceled')
       or p_customer_id is null or p_customer_id !~ '^cus_[A-Za-z0-9]{8,200}$'
       or p_subscription_id is null or p_subscription_id !~ '^sub_[A-Za-z0-9]{8,200}$'
       or p_period_start is null or p_period_end is null
       or p_period_end <= p_period_start then
        raise exception 'invalid Stripe subscription event payload'
            using errcode = '22023';
    end if;

    select subscription.* into subscription_row
    from public.organization_subscriptions as subscription
    where subscription.organization_id = p_organization_id
    for update;
    if not found then
        raise exception 'organization subscription was not initialized'
            using errcode = '22023';
    end if;

    if not exists (
        select 1 from public.ai_subscription_plans as plan
        where plan.plan_code = p_plan_code
    ) then
        raise exception 'unknown subscription plan' using errcode = '22023';
    end if;

    insert into public.stripe_webhook_events (
        event_id, event_type, event_created_at, payload_sha256,
        organization_id, plan_code, subscription_status
    ) values (
        p_event_id, p_event_type, p_event_created_at, p_payload_sha256,
        p_organization_id, p_plan_code, p_status
    )
    on conflict (event_id) do nothing;

    get diagnostics inserted_count = row_count;
    if inserted_count = 0 then
        select payload_sha256 into existing_hash
        from public.stripe_webhook_events
        where event_id = p_event_id;
        if existing_hash is distinct from p_payload_sha256 then
            raise exception 'Stripe event identifier was reused with a different payload'
                using errcode = '22023';
        end if;
        return 'duplicate';
    end if;

    -- Stripe delivery order is not guaranteed; stale events are recorded but cannot roll back state.
    if subscription_row.billing_event_created_at is not null
       and p_event_created_at <= subscription_row.billing_event_created_at then
        return 'stale';
    end if;

    update public.organization_subscriptions
       set plan_code = p_plan_code,
           status = p_status,
           billing_provider = 'stripe',
           billing_customer_id = p_customer_id,
           billing_subscription_id = p_subscription_id,
           current_period_start = p_period_start,
           current_period_end = p_period_end,
           billing_event_created_at = p_event_created_at,
           updated_at = now()
     where organization_id = p_organization_id;

    get diagnostics updated_count = row_count;
    if updated_count <> 1 then
        raise exception 'organization subscription update failed';
    end if;

    return 'applied';
end;
$$;

revoke all on function public.apply_stripe_subscription_event(
    text, text, timestamptz, text, uuid, text, text, text, text, timestamptz, timestamptz
) from public, anon, authenticated;
grant execute on function public.apply_stripe_subscription_event(
    text, text, timestamptz, text, uuid, text, text, text, text, timestamptz, timestamptz
) to service_role;

commit;
