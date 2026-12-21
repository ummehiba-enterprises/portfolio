create extension if not exists pgcrypto;
create table if not exists public.leads (
 id uuid primary key default gen_random_uuid(),
 business_name text not null,
 email text not null,
 email_hash text not null unique,
 status text not null default 'NEW_LEAD',
 metadata jsonb not null default '{}'::jsonb,
 created_at timestamptz not null default now(),
 updated_at timestamptz not null default now()
);
alter table public.leads enable row level security;
