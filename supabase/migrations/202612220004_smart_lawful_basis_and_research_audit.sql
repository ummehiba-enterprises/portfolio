-- Add durable domain and per-prospect lawful-basis / rejection audit fields.
alter table public.prospect_research_queue
  add column if not exists domain text,
  add column if not exists email text,
  add column if not exists rejection_reason text,
  add column if not exists legal_basis text,
  add column if not exists jurisdiction text,
  add column if not exists email_type text,
  add column if not exists lia_recorded boolean not null default false,
  add column if not exists lia_purpose text,
  add column if not exists lia_necessity text,
  add column if not exists lia_balancing text;

create index if not exists prospect_research_queue_domain_idx
  on public.prospect_research_queue (domain);
create index if not exists prospect_research_queue_rejection_reason_idx
  on public.prospect_research_queue (rejection_reason);
