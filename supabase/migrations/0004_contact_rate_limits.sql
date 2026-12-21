create table if not exists public.contact_rate_limits (
 bucket_key text primary key,
 window_started_at timestamptz not null,
 request_count integer not null default 0 check (request_count >= 0),
 updated_at timestamptz not null default now()
);
alter table public.contact_rate_limits enable row level security;
