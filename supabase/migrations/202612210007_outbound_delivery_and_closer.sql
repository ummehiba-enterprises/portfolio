create table if not exists public.outbound_delivery_ledger (
 id uuid primary key default gen_random_uuid(),
 run_id text not null,
 campaign_key text not null,
 recipient_hash text not null,
 recipient_email text not null,
 provider text not null,
 provider_message_id text,
 status text not null check (status in ('CLAIMED','SENT','DELIVERED','HARD_BOUNCED','COMPLAINED','FAILED')),
 sent_at timestamptz,
 created_at timestamptz not null default now(),
 updated_at timestamptz not null default now(),
 unique (campaign_key, recipient_hash)
);
create index if not exists outbound_delivery_ledger_sent_at_idx on public.outbound_delivery_ledger(sent_at desc);
create index if not exists outbound_delivery_ledger_status_sent_idx on public.outbound_delivery_ledger(status,sent_at desc);
alter table public.outbound_delivery_ledger enable row level security;
revoke all on public.outbound_delivery_ledger from public, anon, authenticated;
grant select,insert,update on public.outbound_delivery_ledger to service_role;

create table if not exists public.closer_deals (
 id uuid primary key default gen_random_uuid(),
 source_lead_id uuid,
 company text not null,
 client_email text not null,
 tier_key text not null,
 tier_label text not null,
 base_amount_usd numeric(12,2) not null check (base_amount_usd >= 1000),
 final_amount_usd numeric(12,2) not null check (final_amount_usd >= 1000),
 sprint boolean not null default false,
 discount_percent numeric(5,2) not null default 0 check (discount_percent between 0 and 10),
 status text not null default 'DEAL_LOCKED',
 approval_token_hash text not null unique,
 approval_expires_at timestamptz not null,
 created_at timestamptz not null default now(),
 updated_at timestamptz not null default now()
);
create index if not exists closer_deals_email_idx on public.closer_deals(client_email);
alter table public.closer_deals enable row level security;
revoke all on public.closer_deals from public, anon, authenticated;
grant select,insert,update on public.closer_deals to service_role;

create table if not exists public.closer_reply_events (
 id uuid primary key default gen_random_uuid(),
 provider_event_id text not null unique,
 client_email text not null,
 intent text not null check (intent in ('INTERESTED','TECHNICAL_OBJECTION','PRICING_NEGOTIATION','OPT_OUT')),
 message_hash text not null,
 outcome text not null,
 created_at timestamptz not null default now()
);
alter table public.closer_reply_events enable row level security;
revoke all on public.closer_reply_events from public, anon, authenticated;
grant select,insert on public.closer_reply_events to service_role;