from pathlib import Path
from scripts.verify_migrations import REQUIRED, audit


def _write_fixture(root: Path, *, include_fk=True):
    for name in REQUIRED:
        table = {
            REQUIRED[0]:"public_contact_rate_limits",
            REQUIRED[1]:"institutional_memory",
            REQUIRED[2]:"platform_leads",
            REQUIRED[3]:"compliance_audit_logs",
        }[name]
        extra = ""
        if table=="platform_leads":
            extra += """
            create table if not exists public.agent_dead_letter_queue (id uuid primary key);
            alter table public.agent_dead_letter_queue enable row level security;
            """
        fk = "foreign_id uuid references public.institutional_memory(id)," if include_fk and table=="platform_leads" else ""
        sql=f"""
        create table if not exists public.{table} (
          id uuid primary key,
          {fk}
          status text
        );
        create index if not exists {table}_status_idx on public.{table}(status);
        alter table public.{table} enable row level security;
        {extra}
        """
        (root/name).write_text(sql,encoding="utf-8")


def test_migration_audit_accepts_idempotent_rls_and_valid_foreign_key(tmp_path):
    _write_fixture(tmp_path)
    result=audit(tmp_path)
    assert result["ok"]
    assert result["foreign_key_count"]==1
    assert set(result["rls_tables"])=={
        "public_contact_rate_limits","institutional_memory","platform_leads",
        "agent_dead_letter_queue","compliance_audit_logs"
    }


def test_migration_audit_fails_closed_when_required_migration_missing(tmp_path):
    _write_fixture(tmp_path)
    (tmp_path/REQUIRED[0]).unlink()
    result=audit(tmp_path)
    assert not result["ok"]
    assert any("missing required migration" in error for error in result["errors"])


def test_migration_audit_rejects_non_idempotent_index(tmp_path):
    _write_fixture(tmp_path)
    path=tmp_path/REQUIRED[2]
    path.write_text(path.read_text().replace("create index if not exists","create index"),encoding="utf-8")
    result=audit(tmp_path)
    assert not result["ok"]
    assert any("non-idempotent" in error for error in result["errors"])


def test_repository_migration_chain_passes_static_audit():
    migration_dir=Path(__file__).resolve().parents[1]/"supabase"/"migrations"
    result=audit(migration_dir)
    assert result["ok"], result["errors"]
    assert result["migrations_found"]==list(REQUIRED)
