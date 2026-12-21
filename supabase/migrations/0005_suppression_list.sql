create table if not exists public.suppression_list (
 id uuid primary key default gen_random_uuid(),
 recipient text,
 domain text,
 reason text not null,
 source_event_id text,
 created_at timestamptz not null default now(),
 check (recipient is not null or domain is not null)
);
create unique index if not exists suppression_recipient_uq on public.suppression_list(lower(recipient)) where recipient is not null;
create unique index if not exists suppression_domain_uq on public.suppression_list(lower(domain)) where domain is not null;
alter table public.suppression_list enable row level security;
