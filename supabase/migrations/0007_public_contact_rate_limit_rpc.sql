-- Use the existing public.public_contact_rate_limits table.
-- Rate-limit key is a SHA-256 hash; raw visitor IP addresses are not persisted.
create or replace function public.consume_public_contact_rate_limit(
  p_contact_hash text,
  p_limit integer default 5,
  p_window_seconds integer default 3600
) returns boolean
language plpgsql
security invoker
set search_path = public
as $$
declare
  v_now timestamptz := clock_timestamp();
  v_id uuid;
  v_count integer;
  v_started timestamptz;
begin
  if p_contact_hash is null or p_contact_hash !~ '^[0-9a-f]{64}$'
     or p_limit is null or p_limit < 1 or p_limit > 100
     or p_window_seconds is null or p_window_seconds < 1 or p_window_seconds > 86400 then
    return false;
  end if;

  perform pg_advisory_xact_lock(hashtextextended(p_contact_hash, 0));

  select id, attempt_count, window_start_at
    into v_id, v_count, v_started
  from public.public_contact_rate_limits
  where contact_hash = p_contact_hash
  order by created_at desc
  limit 1
  for update;

  if not found then
    insert into public.public_contact_rate_limits
      (ip_address, contact_hash, attempt_count, window_start_at)
    values ('sha256:' || p_contact_hash, p_contact_hash, 1, v_now);
    return true;
  end if;

  if v_started <= v_now - make_interval(secs => p_window_seconds) then
    update public.public_contact_rate_limits
       set attempt_count = 1, window_start_at = v_now
     where id = v_id;
    return true;
  end if;

  update public.public_contact_rate_limits
     set attempt_count = v_count + 1
   where id = v_id;

  return v_count < p_limit;
end;
$$;

revoke all on function public.consume_public_contact_rate_limit(text, integer, integer) from public, anon, authenticated;
grant execute on function public.consume_public_contact_rate_limit(text, integer, integer) to service_role;
