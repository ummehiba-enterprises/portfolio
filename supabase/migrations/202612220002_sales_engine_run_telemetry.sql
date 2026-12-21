-- Durable end-of-run telemetry fields. Existing legacy counters remain populated.
alter table public.sales_engine_runs
  add column if not exists discovered integer not null default 0,
  add column if not exists rejected integer not null default 0,
  add column if not exists staged integer not null default 0,
  add column if not exists cold_sent integer not null default 0,
  add column if not exists replies_sent integer not null default 0,
  add column if not exists status text not null default 'UNKNOWN'
    check (status in ('SUCCESS','PARTIAL','FAILED','TIMEOUT','UNKNOWN')),
  add column if not exists telemetry_payload jsonb not null default '{}'::jsonb;

alter table public.sales_engine_runs enable row level security;
revoke all on public.sales_engine_runs from public, anon, authenticated;
grant select, insert, update on public.sales_engine_runs to service_role;
