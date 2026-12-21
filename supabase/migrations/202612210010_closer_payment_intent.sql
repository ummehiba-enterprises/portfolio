-- Persist payment-intent state and support the complete inbound intent lifecycle.
alter table public.closer_deals
  add column if not exists lead_id uuid,
  add column if not exists recipient_hash text,
  add column if not exists payment_intent_detected_at timestamptz;

-- Backfill the stable lead key from the original relationship column.
update public.closer_deals
set lead_id = source_lead_id
where lead_id is null and source_lead_id is not null;

create index if not exists closer_deals_lead_id_idx on public.closer_deals(lead_id);
create index if not exists closer_deals_recipient_hash_idx on public.closer_deals(recipient_hash);

alter table public.closer_reply_events
  drop constraint if exists closer_reply_events_intent_check;
alter table public.closer_reply_events
  add constraint closer_reply_events_intent_check
  check (intent in ('INTERESTED','TECHNICAL_OBJECTION','PRICING_NEGOTIATION','OPT_OUT','PAYMENT_INTENT'));
