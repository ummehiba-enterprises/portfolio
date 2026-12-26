-- CMD-103: explicit retry classification and reconciled qualification metrics.
alter table public.outbound_delivery_ledger
  add column if not exists failure_type text,
  add column if not exists retry_count integer not null default 0,
  add column if not exists max_retries integer not null default 0,
  add column if not exists next_retry_at timestamptz;

alter table public.outbound_delivery_ledger
  drop constraint if exists outbound_delivery_ledger_failure_type_check;

alter table public.outbound_delivery_ledger
  add constraint outbound_delivery_ledger_failure_type_check
  check (failure_type is null or failure_type in ('temporary', 'hard_bounce', 'soft_bounce', 'unknown'));

alter table public.outbound_delivery_ledger
  add constraint outbound_delivery_ledger_retry_count_nonnegative
  check (retry_count >= 0 and max_retries >= 0);

alter table public.sales_engine_runs
  add column if not exists qualified_count integer not null default 0;

-- Historical provider failures without diagnostic evidence are unknown, never
-- presumed to be bounces and never eligible for automatic retry.
update public.outbound_delivery_ledger
set failure_type = 'unknown',
    retry_count = 0,
    max_retries = 0,
    next_retry_at = null,
    error_details = coalesce(error_details, '{}'::jsonb) ||
      jsonb_build_object(
        'legacy_failure_classification', 'unknown',
        'legacy_classification_reason',
        case
          when error_details->>'http_status' = '403'
            and coalesce(error_details->>'error_message', '') ilike '%1010%'
            then 'provider_edge_block_no_mailbox_bounce_evidence'
          else 'missing_provider_diagnostic_no_safe_classification'
        end
      )
where status = 'FAILED'
  and provider = 'resend'
  and failure_type is null;
