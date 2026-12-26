-- CMD-98: terminal research status, Gmail DSN states, and truthful run counters.
-- No outbound sends, provider calls, or payment actions are performed by this migration.

alter table public.prospect_research_queue
  drop constraint if exists prospect_research_queue_status_check;
alter table public.prospect_research_queue
  add constraint prospect_research_queue_status_check
  check (status in (
    'RESEARCHED','CRAWLED','VERIFIED','READY_FOR_DISPATCH',
    'QUALIFIED','NO_WEBSITE','NO_PUBLIC_CONTACT','NO_ELIGIBLE_CONTACT',
    'OUTREACH_READY','ARCHIVED'
  ));

alter table public.outbound_delivery_ledger
  drop constraint if exists outbound_delivery_ledger_status_check;
alter table public.outbound_delivery_ledger
  add constraint outbound_delivery_ledger_status_check
  check (status in (
    'QUEUED','CLAIMED','SENT','DELIVERED','SUPPRESSED',
    'HARD_BOUNCED','SOFT_BOUNCED','COMPLAINED','FAILED'
  ));

alter table public.sales_engine_runs
  add column if not exists emails_accepted_count integer not null default 0,
  add column if not exists emails_delivered_count integer not null default 0,
  add column if not exists emails_bounced_count integer not null default 0,
  add column if not exists replies_received_count integer not null default 0;
