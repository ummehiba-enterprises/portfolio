create table if not exists public.public_contact_rate_limits (
 ip_hash text primary key,
 window_started_at timestamptz not null,
 request_count integer not null check(request_count>=0),
 updated_at timestamptz not null default now()
);
alter table public.public_contact_rate_limits enable row level security;
revoke all on public.public_contact_rate_limits from anon,authenticated;
grant select,insert,update,delete on public.public_contact_rate_limits to service_role;
create or replace function public.consume_public_contact_rate_limit(p_ip_hash text,p_limit integer default 5,p_window_seconds integer default 3600)
returns jsonb language plpgsql security invoker set search_path=public,pg_temp as $$
declare current_row public.public_contact_rate_limits%rowtype; now_at timestamptz:=now();
begin
 if p_ip_hash is null or length(p_ip_hash)<>64 or p_limit<1 or p_window_seconds<1 then raise exception 'invalid rate limit arguments'; end if;
 insert into public.public_contact_rate_limits(ip_hash,window_started_at,request_count,updated_at) values(p_ip_hash,now_at,1,now_at)
 on conflict(ip_hash) do update set
 window_started_at=case when public.public_contact_rate_limits.window_started_at+make_interval(secs=>p_window_seconds)<=now_at then now_at else public.public_contact_rate_limits.window_started_at end,
 request_count=case when public.public_contact_rate_limits.window_started_at+make_interval(secs=>p_window_seconds)<=now_at then 1 else public.public_contact_rate_limits.request_count+1 end,
 updated_at=now_at;
 select * into current_row from public.public_contact_rate_limits where ip_hash=p_ip_hash;
 return jsonb_build_object('allowed',current_row.request_count<=p_limit,'remaining',greatest(p_limit-current_row.request_count,0));
end $$;
revoke all on function public.consume_public_contact_rate_limit(text,integer,integer) from public,anon,authenticated;
grant execute on function public.consume_public_contact_rate_limit(text,integer,integer) to service_role;
