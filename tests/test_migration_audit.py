from pathlib import Path

from scripts.verify_migrations import audit


def _write_fixture(root: Path, count: int = 9):
    for index in range(1, count + 1):
        name = f"202612210{index:03d}_migration_{index:02d}.sql"
        if index == 1:
            sql = """
            create table if not exists public.public_contact_rate_limits (
              id uuid primary key,
              ip_address text not null,
              contact_hash text not null,
              attempt_count integer not null check (attempt_count >= 0)
            );
            alter table public.public_contact_rate_limits enable row level security;
            """
        elif index == 2:
            sql = """
            create table if not exists public.institutional_memory (
              id uuid primary key, category text not null, content text not null
            );
            alter table public.institutional_memory enable row level security;
            """
        elif index == 3:
            sql = """
            create table if not exists public.platform_leads (id uuid primary key);
            create table if not exists public.agent_dead_letter_queue (id uuid primary key);
            alter table public.platform_leads enable row level security;
            alter table public.agent_dead_letter_queue enable row level security;
            """
        elif index == 4:
            sql = """
            create table if not exists public.compliance_audit_logs (id uuid primary key);
            alter table public.compliance_audit_logs enable row level security;
            """
        elif index == 7:
            sql = """
            create table if not exists public.outbound_delivery_ledger (
              id uuid primary key, recipient_email text not null, status text not null
            );
            alter table public.outbound_delivery_ledger enable row level security;
            """
        elif index == 9:
            sql = """
            alter table public.outbound_delivery_ledger
              add column if not exists subject text,
              add column if not exists body_text text,
              add column if not exists text text,
              add column if not exists body_html text,
              add column if not exists html text,
              add column if not exists metadata jsonb,
              add column if not exists source text,
              add column if not exists priority_score integer,
              add column if not exists scheduled_at timestamptz;
            """
        else:
            sql = "-- migration intentionally contains no new table definitions\n"
        (root / name).write_text(sql, encoding="utf-8")


def test_audit_discovers_and_validates_all_nine_migrations(tmp_path):
    _write_fixture(tmp_path)
    result = audit(tmp_path)
    assert result["ok"], result["errors"]
    assert result["migration_count"] == 9
    assert len(result["migrations_found"]) == 9
    assert result["migrations_found"][0].endswith("migration_01.sql")
    assert result["migrations_found"][-1].endswith("migration_09.sql")


def test_audit_fails_when_any_numbered_migration_is_missing(tmp_path):
    _write_fixture(tmp_path)
    (tmp_path / "202612210005_migration_05.sql").unlink()
    result = audit(tmp_path)
    assert not result["ok"]
    assert result["migration_count"] == 8


def test_audit_requires_complete_dispatcher_queue_columns(tmp_path):
    _write_fixture(tmp_path)
    path = tmp_path / "202612210009_migration_09.sql"
    path.write_text("alter table public.outbound_delivery_ledger add column subject text;", encoding="utf-8")
    result = audit(tmp_path)
    assert not result["ok"]
    assert any("migration definitions missing columns" in error for error in result["errors"])


def test_repository_migration_chain_discovers_twenty_migrations():
    migration_dir = Path(__file__).resolve().parents[1] / "supabase" / "migrations"
    result = audit(migration_dir)
    assert result["migration_count"] == 20
    assert len(result["migrations_found"]) == 20
    assert any(name.endswith("202612210010_closer_payment_intent.sql") for name in result["migrations_found"])
    assert any(name.endswith("202612220001_closer_deal_invoice.sql") for name in result["migrations_found"])
    assert any(name.endswith("202612220002_sales_engine_run_telemetry.sql") for name in result["migrations_found"])
    assert any(name.endswith("202612220003_prospect_research_queue.sql") for name in result["migrations_found"])
    assert any(name.endswith("202612230001_cmd67_queue_lifecycle.sql") for name in result["migrations_found"])
    assert any(name.endswith("202612240001_cmd73_queue_constraint_preflight.sql") for name in result["migrations_found"])
    assert any(name.endswith("202612240002_cmd76_production_p0_integrity.sql") for name in result["migrations_found"])
    assert any(name.endswith("202612260001_cmd98_delivery_and_queue_reliability.sql") for name in result["migrations_found"])
    assert any(name.endswith("202612260002_cmd103_retry_and_telemetry.sql") for name in result["migrations_found"])
    assert result["ok"], result["errors"]
