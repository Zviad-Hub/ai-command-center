-- Versioned provider token prices and immutable per-event cost snapshots.
begin;

create table if not exists public.ai_model_price_book (
    provider text not null check (provider ~ '^[a-z0-9_-]{1,40}$'),
    model text not null check (char_length(model) between 1 and 120),
    effective_from timestamptz not null,
    effective_until timestamptz,
    input_usd_per_million numeric(20,10) not null check (input_usd_per_million >= 0),
    output_usd_per_million numeric(20,10) not null check (output_usd_per_million >= 0),
    source_url text not null check (source_url ~ '^https://'),
    verified_at timestamptz not null,
    primary key (provider, model, effective_from),
    constraint ai_model_price_period_valid check (
        effective_until is null or effective_until > effective_from
    )
);

alter table public.ai_model_price_book enable row level security;
revoke all on public.ai_model_price_book from public, anon, authenticated, service_role;

-- Prices are paid-tier list prices checked on 2026-11-29.
-- Groq: openai/gpt-oss-120b = $0.15 input / $0.60 output per 1M tokens.
-- Gemini 3.8 Flash: $0.75 / $3.75 through 2026-12-31, then $1.50 / $7.50 from 2027-01-01.
insert into public.ai_model_price_book (
    provider, model, effective_from, effective_until,
    input_usd_per_million, output_usd_per_million, source_url, verified_at
) values
(
    'groq', 'openai/gpt-oss-120b',
    '2026-11-29 00:00:00+00', null,
    0.15, 0.60,
    'https://console.groq.com/docs/model/openai/gpt-oss-120b',
    '2026-11-29 00:00:00+00'
),
(
    'gemini', 'gemini-3.8-flash',
    '2026-11-29 00:00:00+00', '2027-01-01 00:00:00+00',
    0.75, 3.75,
    'https://ai.google.dev/gemini-api/docs/pricing',
    '2026-11-29 00:00:00+00'
),
(
    'gemini', 'gemini-3.8-flash',
    '2027-01-01 00:00:00+00', null,
    1.50, 7.50,
    'https://ai.google.dev/gemini-api/docs/pricing',
    '2026-11-29 00:00:00+00'
)
on conflict (provider, model, effective_from) do nothing;

alter table public.organization_task_usage_events
    add column if not exists cost_usd numeric(24,12),
    add column if not exists price_effective_from timestamptz;

create or replace function app_private.snapshot_ai_usage_cost()
returns trigger
language plpgsql
security definer
set search_path = pg_catalog, public
as $$
declare
    selected_price public.ai_model_price_book%rowtype;
begin
    select price.* into selected_price
    from public.ai_model_price_book as price
    where price.provider = lower(new.provider)
      and price.model = new.model
      and new.created_at >= price.effective_from
      and (price.effective_until is null or new.created_at < price.effective_until)
    order by price.effective_from desc
    limit 1;

    if found then
        new.cost_usd := round(
            (
                new.prompt_tokens * selected_price.input_usd_per_million
                + new.completion_tokens * selected_price.output_usd_per_million
            ) / 1000000,
            12
        );
        new.price_effective_from := selected_price.effective_from;
    else
        new.cost_usd := null;
        new.price_effective_from := null;
    end if;
    return new;
end;
$$;

drop trigger if exists organization_task_usage_cost_snapshot
    on public.organization_task_usage_events;
create trigger organization_task_usage_cost_snapshot
    before insert or update of provider, model, prompt_tokens, completion_tokens, created_at
    on public.organization_task_usage_events
    for each row execute function app_private.snapshot_ai_usage_cost();

-- Backfill events recorded before this pricing migration.
update public.organization_task_usage_events
set prompt_tokens = prompt_tokens;

revoke all on function app_private.snapshot_ai_usage_cost() from public, anon, authenticated;

commit;
