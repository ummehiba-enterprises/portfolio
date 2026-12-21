-- Atomic, privacy-preserving public inquiry rate limiting.
create table if not exists public.public_contact_rate_limits (
  contact_hash text primary key,
  window_started_at timestamptz not null,
  request_count integer not null check (request_count >= 0),
  updated_at timestamptz not null default now()
);
alter table public.public_contact_rate_limits enable row level security;
revoke all on public.public_contact_rate_limits from anon, authenticated;
grant all on public.public_contact_rate_limits to service_role;

create or replace function public.consume_public_contact_rate_limit(
  p_contact_hash text,
  p_limit integer default 5,
  p_window_seconds integer default 3600
) returns boolean
language plpgsql
security definer
set search_path = public
as $$
declare
  v_now timestamptz := now();
  v_allowed boolean := false;
begin
  if p_contact_hash is null or length(p_contact_hash) <> 64
     or p_limit < 1 or p_limit > 100
     or p_window_seconds < 1 or p_window_seconds > 86400 then
    return false;
  end if;

  insert into public.public_contact_rate_limits
    (contact_hash, window_started_at, request_count, updated_at)
  values (p_contact_hash, v_now, 1, v_now)
  on conflict (contact_hash) do update
    set window_started_at = case
          when public.public_contact_rate_limits.window_started_at
               <= v_now - make_interval(secs => p_window_seconds)
          then v_now else public.public_contact_rate_limits.window_started_at end,
        request_count = case
          when public.public_contact_rate_limits.window_started_at
               <= v_now - make_interval(secs => p_window_seconds)
          then 1 else public.public_contact_rate_limits.request_count + 1 end,
        updated_at = v_now
  returning request_count <= p_limit into v_allowed;

  return coalesce(v_allowed, false);
end;
$$;

revoke all on function public.consume_public_contact_rate_limit(text, integer, integer) from public, anon, authenticated;
grant execute on function public.consume_public_contact_rate_limit(text, integer, integer) to service_role;
