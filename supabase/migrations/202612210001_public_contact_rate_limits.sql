-- Reuse the existing public_contact_rate_limits table and its contact_hash/window_start_at columns.
-- Only hashed IP values are stored in contact_hash; raw client IP addresses are not persisted.
create unique index if not exists public_contact_rate_limits_contact_hash_uidx
  on public.public_contact_rate_limits(contact_hash);
create or replace function public.consume_public_contact_rate_limit(
 p_contact_hash text,p_limit integer default 5,p_window_seconds integer default 3600
) returns jsonb language plpgsql security invoker set search_path=public,pg_temp as $$
declare current_row public.public_contact_rate_limits%rowtype; now_at timestamptz:=now();
begin
 if p_contact_hash is null or length(p_contact_hash)<>64 or p_limit<1 or p_window_seconds<1 then
   raise exception 'invalid rate limit arguments';
 end if;
 insert into public.public_contact_rate_limits(contact_hash,ip_address,attempt_count,window_start_at)
 values(p_contact_hash,'[hashed]',1,now_at)
 on conflict(contact_hash) do update set
   attempt_count=case when public.public_contact_rate_limits.window_start_at+make_interval(secs=>p_window_seconds)<=now_at then 1 else public.public_contact_rate_limits.attempt_count+1 end,
   window_start_at=case when public.public_contact_rate_limits.window_start_at+make_interval(secs=>p_window_seconds)<=now_at then now_at else public.public_contact_rate_limits.window_start_at end;
 select * into current_row from public.public_contact_rate_limits where contact_hash=p_contact_hash;
 return jsonb_build_object('allowed',current_row.attempt_count<=p_limit,'remaining',greatest(p_limit-current_row.attempt_count,0));
end $$;
revoke all on function public.consume_public_contact_rate_limit(text,integer,integer) from public,anon,authenticated;
grant execute on function public.consume_public_contact_rate_limit(text,integer,integer) to service_role;
