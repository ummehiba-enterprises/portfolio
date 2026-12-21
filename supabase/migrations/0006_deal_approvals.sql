create table if not exists public.deal_approvals (
 id uuid primary key default gen_random_uuid(),
 lead_id uuid not null references public.leads(id),
 quote_usd integer not null check (quote_usd >= 1000),
 scope jsonb not null,
 token_hash text not null unique,
 expires_at timestamptz not null,
 approved_at timestamptz,
 created_at timestamptz not null default now()
);
alter table public.deal_approvals enable row level security;
