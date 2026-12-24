-- CMD-73: expose the live queue status CHECK definition to service-role preflight only.
create or replace function public.get_queue_status_constraint()
returns text
language sql
stable
security invoker
set search_path = pg_catalog, public
as $$
  select pg_get_constraintdef(c.oid)
  from pg_constraint as c
  where c.conrelid = 'public.prospect_research_queue'::regclass
    and c.conname = 'prospect_research_queue_status_check'
    and c.contype = 'c'
$$;

revoke all on function public.get_queue_status_constraint() from public;
revoke all on function public.get_queue_status_constraint() from anon, authenticated;
grant execute on function public.get_queue_status_constraint() to service_role;
