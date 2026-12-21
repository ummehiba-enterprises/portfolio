-- Extend the durable outbound ledger for native Closer response delivery.
alter table public.outbound_delivery_ledger
  drop constraint if exists outbound_delivery_ledger_status_check;
alter table public.outbound_delivery_ledger
  add constraint outbound_delivery_ledger_status_check
  check (status in ('QUEUED','CLAIMED','SENT','DELIVERED','HARD_BOUNCED','COMPLAINED','FAILED','SUPPRESSED'));

alter table public.outbound_delivery_ledger
  add column if not exists subject text,
  add column if not exists text text,
  add column if not exists html text,
  add column if not exists metadata jsonb,
  add column if not exists source text;

-- Native Closer creates a deal record before a client explicitly locks a deal;
-- approval token fields are therefore nullable until a signed approval is issued.
alter table public.closer_deals
  alter column approval_token_hash drop not null,
  alter column approval_expires_at drop not null;
