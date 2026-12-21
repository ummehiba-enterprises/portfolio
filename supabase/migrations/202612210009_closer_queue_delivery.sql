-- Bring the durable outbound ledger into alignment with the native Closer dispatcher.
-- Keep this migration safe to replay against environments where some columns already exist.
alter table public.outbound_delivery_ledger
  drop constraint if exists outbound_delivery_ledger_status_check;
alter table public.outbound_delivery_ledger
  add constraint outbound_delivery_ledger_status_check
  check (status in ('QUEUED', 'CLAIMED', 'SENT', 'DELIVERED', 'SUPPRESSED', 'HARD_BOUNCED', 'COMPLAINED', 'FAILED'));

alter table public.outbound_delivery_ledger
  add column if not exists subject text,
  add column if not exists body_text text,
  add column if not exists text text,
  add column if not exists body_html text,
  add column if not exists html text,
  add column if not exists metadata jsonb not null default '{}'::jsonb,
  add column if not exists source text not null default 'CLOSER_REPLY',
  add column if not exists lead_id uuid,
  add column if not exists priority_score integer not null default 100,
  add column if not exists scheduled_at timestamptz not null default now();

-- Native Closer creates a deal before the client explicitly approves it.
alter table public.closer_deals
  alter column approval_token_hash drop not null,
  alter column approval_expires_at drop not null;
