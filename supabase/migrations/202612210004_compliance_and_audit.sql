-- Compliance evaluation audit trail; no public client access.
create table if not exists public.compliance_audit_logs (
  id uuid primary key default gen_random_uuid(),
  lead_id text not null,
  jurisdiction text not null,
  compliance_status text not null check (compliance_status in ('COMPLIANT', 'REJECTED', 'SUPPRESSED')),
  lia_basis text not null default '',
  headers_snapshot jsonb not null default '{}'::jsonb,
  evaluated_at timestamptz not null default now()
);
create index if not exists compliance_audit_logs_lead_id_idx
  on public.compliance_audit_logs (lead_id);
create index if not exists compliance_audit_logs_jurisdiction_idx
  on public.compliance_audit_logs (jurisdiction);
create index if not exists compliance_audit_logs_status_idx
  on public.compliance_audit_logs (compliance_status);
alter table public.compliance_audit_logs enable row level security;
-- No anon/authenticated policies; access requires a trusted server-side client.
