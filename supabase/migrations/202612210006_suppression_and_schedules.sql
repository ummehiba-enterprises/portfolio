-- Durable unsubscribe/suppression records. This table is service-role only.
create table if not exists public.suppression_list (
  id uuid primary key default gen_random_uuid(),
  canonical_email text unique not null,
  email_hash text unique not null,
  reason text not null,
  source text not null,
  created_at timestamptz not null default now(),
  constraint suppression_email_lowercase check (canonical_email = lower(btrim(canonical_email))),
  constraint suppression_email_nonempty check (length(canonical_email) between 3 and 254),
  constraint suppression_hash_sha256 check (email_hash ~ '^[a-f0-9]{64}$'),
  constraint suppression_reason_nonempty check (length(btrim(reason)) > 0),
  constraint suppression_source_nonempty check (length(btrim(source)) > 0)
);

create index if not exists suppression_list_canonical_email_idx
  on public.suppression_list (canonical_email);
create index if not exists suppression_list_email_hash_idx
  on public.suppression_list (email_hash);

alter table public.suppression_list enable row level security;
revoke all on table public.suppression_list from public, anon, authenticated;
grant select, insert, delete on table public.suppression_list to service_role;
