\set ON_ERROR_STOP on

reset role;
set role service_role;

do $$
declare
    first_result text;
    duplicate_result text;
begin
    first_result := public.apply_stripe_subscription_event(
        'evt_123456789012345678901234',
        'customer.subscription.updated',
        '2026-11-29 00:00:00+00',
        repeat('a', 64),
        '20000000-0000-4000-8000-000000000001',
        'starter',
        'active',
        'cus_123456789012345678901234',
        'sub_123456789012345678901234',
        '2026-11-29 00:00:00+00',
        '2026-12-29 00:00:00+00'
    );
    if first_result <> 'applied' then
        raise exception 'first Stripe event was not applied: %', first_result;
    end if;

    duplicate_result := public.apply_stripe_subscription_event(
        'evt_123456789012345678901234',
        'customer.subscription.updated',
        '2026-11-29 00:00:00+00',
        repeat('a', 64),
        '20000000-0000-4000-8000-000000000001',
        'starter',
        'active',
        'cus_123456789012345678901234',
        'sub_123456789012345678901234',
        '2026-11-29 00:00:00+00',
        '2026-12-29 00:00:00+00'
    );
    if duplicate_result <> 'duplicate' then
        raise exception 'replayed Stripe event was not idempotent: %', duplicate_result;
    end if;

    duplicate_result := public.apply_stripe_subscription_event(
        'evt_323456789012345678901234',
        'customer.subscription.updated',
        '2026-11-28 00:00:00+00',
        repeat('d', 64),
        '20000000-0000-4000-8000-000000000001',
        'pro',
        'canceled',
        'cus_123456789012345678901234',
        'sub_123456789012345678901234',
        '2026-11-29 00:00:00+00',
        '2026-12-29 00:00:00+00'
    );
    if duplicate_result <> 'stale' then
        raise exception 'out-of-order Stripe event was not ignored: %', duplicate_result;
    end if;

    begin
        perform public.apply_stripe_subscription_event(
            'evt_123456789012345678901234',
            'customer.subscription.updated',
            '2026-11-29 00:00:00+00',
            repeat('b', 64),
            '20000000-0000-4000-8000-000000000001',
            'starter',
            'active',
            'cus_123456789012345678901234',
            'sub_123456789012345678901234',
            '2026-11-29 00:00:00+00',
            '2026-12-29 00:00:00+00'
        );
        raise exception 'Stripe event ID reuse with a different payload was accepted';
    exception
        when invalid_parameter_value then null;
    end;
end;
$$;

reset role;

do $$
declare
    current_plan text;
    current_status text;
    current_provider text;
    event_count integer;
begin
    select plan_code, status, billing_provider
      into current_plan, current_status, current_provider
    from public.organization_subscriptions
    where organization_id = '20000000-0000-4000-8000-000000000001';

    if current_plan <> 'starter' or current_status <> 'active' or current_provider <> 'stripe' then
        raise exception 'Stripe subscription was not synchronized to the organization';
    end if;

    select count(*) into event_count
    from public.stripe_webhook_events
    where event_id in (
        'evt_123456789012345678901234',
        'evt_323456789012345678901234'
    );
    if event_count <> 2 then
        raise exception 'Stripe webhook events were not recorded exactly once each';
    end if;
end;
$$;

set role authenticated;
select set_config('request.jwt.claim.sub', '11111111-1111-4111-8111-111111111111', false);

do $$
begin
    begin
        perform public.apply_stripe_subscription_event(
            'evt_223456789012345678901234',
            'customer.subscription.updated',
            '2026-11-29 00:00:00+00',
            repeat('c', 64),
            '20000000-0000-4000-8000-000000000001',
            'starter',
            'active',
            'cus_223456789012345678901234',
            'sub_223456789012345678901234',
            '2026-11-29 00:00:00+00',
            '2026-12-29 00:00:00+00'
        );
        raise exception 'authenticated user executed the Stripe sync RPC';
    exception
        when insufficient_privilege then null;
    end;

    begin
        perform count(*) from public.stripe_webhook_events;
        raise exception 'authenticated user can read Stripe webhook events';
    exception
        when insufficient_privilege then null;
    end;
end;
$$;

reset role;
select 'Stripe subscription webhook checks passed' as result;
