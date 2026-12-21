-- Public contact rate-limit state. Access is restricted to trusted server-side code.
create table if not exists public.public_contact_rate_limits (
  id uuid primary key default gen_random_uuid(),
  ip_address text not null,
  contact_hash text not null,
  attempt_count integer not null default 0 check (attempt_count >= 0),
  window_start_at timestamptz not null default now(),
  created_at timestamptz not null default now()
);

create index if not exists public_contact_rate_limits_ip_address_idx
  on public.public_contact_rate_limits (ip_address);
create index if not exists public_contact_rate_limits_contact_hash_idx
  on public.public_contact_rate_limits (contact_hash);

alter table public.public_contact_rate_limits enable row level security;
-- No anon/authenticated policies: trusted service-side access only.
