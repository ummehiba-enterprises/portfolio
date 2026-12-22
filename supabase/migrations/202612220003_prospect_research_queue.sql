-- Queue A: researched public businesses, independent from outbound authorization.
create table if not exists public.prospect_research_queue (
  id uuid primary key default gen_random_uuid(),
  source_reference text not null,
  source_hash text not null unique,
  business_name text not null,
  website_url text,
  source text not null default 'unknown',
  country text,
  region text,
  niche text,
  status text not null default 'RESEARCHED'
    check (status in ('RESEARCHED','QUALIFIED','NO_WEBSITE','NO_PUBLIC_CONTACT','OUTREACH_READY','ARCHIVED')),
  last_seen_at timestamptz not null default now(),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);
create index if not exists prospect_research_queue_status_seen_idx
  on public.prospect_research_queue (status, last_seen_at desc);
create index if not exists prospect_research_queue_country_idx
  on public.prospect_research_queue (country, region);
alter table public.prospect_research_queue enable row level security;
revoke all on public.prospect_research_queue from public, anon, authenticated;
grant select, insert, update on public.prospect_research_queue to service_role;
