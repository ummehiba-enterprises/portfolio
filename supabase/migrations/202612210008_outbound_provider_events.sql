create table if not exists public.outbound_provider_events (
 id uuid primary key default gen_random_uuid(),
 provider_event_id text not null unique,
 provider_message_id text not null,
 event_type text not null,
 recipient_hash text,
 received_at timestamptz not null default now()
);
create index if not exists outbound_provider_events_message_idx on public.outbound_provider_events(provider_message_id);
alter table public.outbound_provider_events enable row level security;
revoke all on public.outbound_provider_events from public,anon,authenticated;
grant select,insert on public.outbound_provider_events to service_role;