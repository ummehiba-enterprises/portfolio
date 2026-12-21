create unique index if not exists leads_email_hash_uq on public.leads(email_hash);
create index if not exists leads_created_idx on public.leads(created_at desc);
