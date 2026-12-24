-- CMD-76: repair production persistence contracts for telemetry, payments, delivery errors and fair queue rotation.
-- Safe to re-run; no outreach or payment event is triggered by this migration.

-- 1) Durable sales-run telemetry. The table may already exist from manual provisioning.
create table if not exists public.sales_engine_runs (
  id uuid primary key default gen_random_uuid(),
  run_id text not null,
  status text not null default 'UNKNOWN',
  discovered integer not null default 0,
  staged integer not null default 0,
  cold_sent integer not null default 0,
  duration_ms bigint not null default 0,
  created_at timestamptz not null default now()
);
alter table public.sales_engine_runs
  add column if not exists run_id text,
  add column if not exists status text not null default 'UNKNOWN',
  add column if not exists discovered integer not null default 0,
  add column if not exists staged integer not null default 0,
  add column if not exists cold_sent integer not null default 0,
  add column if not exists duration_ms bigint not null default 0,
  add column if not exists discovered_count integer not null default 0,
  add column if not exists verified_ready_count integer not null default 0,
  add column if not exists held_count integer not null default 0,
  add column if not exists rejected_count integer not null default 0,
  add column if not exists mx_verified_count integer not null default 0,
  add column if not exists emails_sent_count integer not null default 0,
  add column if not exists bounces_count integer not null default 0,
  add column if not exists rejected integer not null default 0,
  add column if not exists replies_sent integer not null default 0,
  add column if not exists telemetry_payload jsonb not null default '{}'::jsonb;
do $$
begin
  if exists (
    select 1 from public.sales_engine_runs
    where run_id is not null
    group by run_id having count(*) > 1
  ) then
    raise exception 'CMD-76: duplicate sales_engine_runs.run_id values; reconcile duplicates before enabling upsert';
  end if;
end $$;
create unique index if not exists sales_engine_runs_run_id_uidx
  on public.sales_engine_runs(run_id);
alter table public.sales_engine_runs enable row level security;
revoke all on public.sales_engine_runs from public, anon, authenticated;
grant select, insert, update on public.sales_engine_runs to service_role;

-- 2) NOWPayments IPN contract. Names match app/api/nowpayments-ipn/route.ts exactly.
create table if not exists public.client_orders (
  id uuid primary key default gen_random_uuid(),
  deal_id uuid references public.closer_deals(id) on delete set null,
  order_id text not null unique,
  provider_invoice_id text not null unique,
  invoice_url text not null,
  provider_payment_id text unique,
  amount_usd numeric(12,2) not null check (amount_usd > 0),
  payment_status text not null default 'PENDING'
    check (payment_status in ('PENDING','PAID_CONFIRMED','FAILED','REFUNDED','EXPIRED')),
  txid text,
  payment_verified_at timestamptz,
  provider text not null default 'NOWPAYMENTS',
  provider_response jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);
create index if not exists client_orders_payment_status_created_idx
  on public.client_orders(payment_status, created_at desc);
create index if not exists client_orders_deal_id_idx
  on public.client_orders(deal_id);
alter table public.client_orders enable row level security;
revoke all on public.client_orders from public, anon, authenticated;
grant select, insert, update on public.client_orders to service_role;

-- 3) Preserve sanitized provider failure details on the existing delivery row.
alter table public.outbound_delivery_ledger
  add column if not exists error_details jsonb not null default '{}'::jsonb;
create index if not exists outbound_delivery_ledger_failed_created_idx
  on public.outbound_delivery_ledger(status, created_at desc)
  where status = 'FAILED';

-- 4) Fair rotation metadata for Queue A. Attempts update this timestamp even on
-- rejection/timeout, so the same newest RESEARCHED rows cannot monopolize batches.
alter table public.prospect_research_queue
  add column if not exists last_processed_at timestamptz;
create index if not exists prospect_research_queue_fair_rotation_idx
  on public.prospect_research_queue(status, last_processed_at asc nulls first, created_at asc)
  where status in ('RESEARCHED','CRAWLED','VERIFIED');
