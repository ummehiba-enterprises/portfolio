-- Institutional memory: categorized, source-attributed operational learnings.
create table if not exists public.institutional_memory (
  id uuid primary key default gen_random_uuid(),
  category text not null check (category in ('failure_mode','negotiation_playbook','provider_reliability')),
  content text not null check (char_length(content) between 1 and 2000),
  source_event text not null,
  confidence numeric(4,3) not null default 0.500 check (confidence >= 0 and confidence <= 1),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique (category, source_event)
);
alter table public.institutional_memory enable row level security;
-- No anon/authenticated policies: service-role-only access by default.
create index if not exists institutional_memory_category_created_idx
  on public.institutional_memory (category, created_at desc);
