create table if not exists public.deal_approval_events (
  deal_id text primary key,
  company text not null,
  tier text not null,
  amount numeric(12,2) not null check (amount > 0),
  status text not null check (status in ('PAYMENT_PENDING')),
  approved_at timestamptz not null default now()
);

alter table public.deal_approval_events enable row level security;
revoke all on public.deal_approval_events from anon, authenticated;
grant select, insert, update, delete on public.deal_approval_events to service_role;
