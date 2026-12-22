-- Persist jurisdiction-specific permission evidence for each discovered contact.
alter table public.prospect_research_queue
  add column if not exists consent_type text,
  add column if not exists source_url text,
  add column if not exists opt_out_included boolean not null default false;

create index if not exists prospect_research_queue_jurisdiction_idx
  on public.prospect_research_queue (jurisdiction, legal_basis);
