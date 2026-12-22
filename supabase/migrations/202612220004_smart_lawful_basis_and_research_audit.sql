-- Add durable domain and per-prospect lawful-basis / rejection audit fields.
alter table public.prospect_research_queue
  add column if not exists domain text,
  add column if not exists email text,
  add column if not exists rejection_reason text,
  add column if not exists legal_basis text,
  add column if not exists jurisdiction text,
  add column if not exists email_type text,
  add column if not exists lia_recorded boolean not null default false,
  add column if not exists lia_purpose text,
  add column if not exists lia_necessity text,
  add column if not exists lia_balancing text;

create index if not exists prospect_research_queue_domain_idx
  on public.prospect_research_queue (domain);
create index if not exists prospect_research_queue_rejection_reason_idx
  on public.prospect_research_queue (rejection_reason);

-- Backfill hostnames on existing research rows before removing known tracking noise.
update public.prospect_research_queue
set domain = lower(regexp_replace(
  split_part(split_part(regexp_replace(coalesce(website_url, source_reference), '^https?://', ''), '/', 1), ':', 1),
  '^www[.]', ''
))
where domain is null and coalesce(website_url, source_reference) is not null;

delete from public.prospect_research_queue q
where exists (
  select 1
  from unnest(array[
    'pinterest.com','doubleclick.net','googleadservices.com','googletagmanager.com',
    'facebook.net','fbcdn.net','twitter.com','instagram.com','tiktok.com',
    'google-analytics.com','hotjar.com','cloudflare.com','amazonaws.com',
    'akamai.net','fastly.net','gravatar.com','wordpress.com','wix.com',
    'squarespace.com','shopify.com','github.io','youtube.com','vimeo.com','t.co'
  ]) as blocked(domain)
  where q.domain = blocked.domain or q.domain like '%.' || blocked.domain
);

-- The runtime junk-domain purge uses the service-role REST DELETE path.
grant delete on public.prospect_research_queue to service_role;
