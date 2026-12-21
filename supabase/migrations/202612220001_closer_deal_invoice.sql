-- Support owner-approved deal state and persisted crypto invoice links.
alter table public.closer_deals
  add column if not exists approved_at timestamptz,
  add column if not exists invoice_url text;

comment on column public.closer_deals.invoice_url is
  'NOWPayments hosted invoice URL created after explicit deal approval.';
