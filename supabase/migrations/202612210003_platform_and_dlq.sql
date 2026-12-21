-- Platform lead staging and agent failure quarantine. No public client access.
create table if not exists public.platform_leads (
  id uuid primary key default gen_random_uuid(),
  platform text not null,
  job_id text not null,
  title text not null default '',
  description text not null default '',
  client_country text,
  payment_verified boolean,
  extracted_budget numeric(14,2),
  contact_hints jsonb not null default '[]'::jsonb,
  canonical_email text,
  contact_hash text,
  tier_key text,
  tier_label text,
  recommended_quote_usd numeric(14,2) not null default 1000 check (recommended_quote_usd >= 1000),
  status text not null default 'READY',
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique (platform, job_id)
);
create index if not exists platform_leads_job_id_idx on public.platform_leads (job_id);
create index if not exists platform_leads_contact_hash_idx on public.platform_leads (contact_hash);
create index if not exists platform_leads_status_idx on public.platform_leads (status);
alter table public.platform_leads enable row level security;

create table if not exists public.agent_dead_letter_queue (
  id uuid primary key default gen_random_uuid(),
  agent_name text not null,
  error_type text not null,
  error_message text not null,
  stack_trace text not null default '',
  payload jsonb,
  retry_count integer not null default 0 check (retry_count >= 0),
  status text not null default 'PENDING_REVIEW' check (status in ('PENDING_REVIEW','RESOLVED')),
  quarantined_at timestamptz not null default now(),
  resolved boolean not null default false
);
create index if not exists agent_dead_letter_queue_status_idx
  on public.agent_dead_letter_queue (status, quarantined_at desc);
alter table public.agent_dead_letter_queue enable row level security;
-- No anon/authenticated policies: service-role-only access by default.
