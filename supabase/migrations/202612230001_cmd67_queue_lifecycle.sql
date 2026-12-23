-- CMD-67: make research lifecycle auditable without authorizing outreach.
alter table public.prospect_research_queue
  drop constraint if exists prospect_research_queue_status_check;
alter table public.prospect_research_queue
  add constraint prospect_research_queue_status_check
  check (status in ('RESEARCHED','CRAWLED','VERIFIED','READY_FOR_DISPATCH',
    'QUALIFIED','NO_WEBSITE','NO_PUBLIC_CONTACT','OUTREACH_READY','ARCHIVED'));

alter table public.prospect_research_queue
  add column if not exists email text,
  add column if not exists mx_verified boolean not null default false,
  add column if not exists mx_hosts jsonb not null default '[]'::jsonb,
  add column if not exists legal_basis text,
  add column if not exists outbound_approved boolean not null default false,
  add column if not exists permission_evidence jsonb not null default '{}'::jsonb,
  add column if not exists platform_lead_id uuid;

create index if not exists prospect_research_queue_ready_idx
  on public.prospect_research_queue (status, last_seen_at desc);
