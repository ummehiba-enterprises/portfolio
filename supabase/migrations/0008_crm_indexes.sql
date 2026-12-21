create index if not exists leads_status_idx on public.leads(status);
create index if not exists contact_rate_limits_updated_idx on public.contact_rate_limits(updated_at);
