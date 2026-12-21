create table if not exists public.lead_status_history (
 id bigint generated always as identity primary key,
 lead_id uuid not null references public.leads(id) on delete cascade,
 from_status text,
 to_status text not null,
 reason text,
 created_at timestamptz not null default now()
);
create index if not exists lead_status_history_lead_idx on public.lead_status_history(lead_id, created_at desc);
alter table public.lead_status_history enable row level security;
