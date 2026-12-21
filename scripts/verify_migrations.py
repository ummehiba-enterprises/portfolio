#!/usr/bin/env python3
"""Audit every Supabase migration file and optionally compare it with live Postgres."""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

MIGRATION_FILE = re.compile(r"^(?P<version>\d{12,})_(?P<name>[a-z0-9_]+)\.sql$")
CREATE_TABLE = re.compile(
    r"create\s+table\s+(?:if\s+not\s+exists\s+)?(?:public\.)?(?P<table>[a-z_][a-z0-9_]*)\s*\((?P<body>.*?)\)\s*;",
    re.I | re.S,
)
ALTER_TABLE = re.compile(
    r"alter\s+table\s+(?:if\s+exists\s+)?(?:public\.)?(?P<table>[a-z_][a-z0-9_]*)\s+(?P<actions>.*?);",
    re.I | re.S,
)
COLUMN = re.compile(r"^\s*(?P<name>[a-z_][a-z0-9_]*)\s+(?!primary\b|unique\b|constraint\b|check\b|foreign\b)(?P<definition>.+)$", re.I)
ADD_COLUMN = re.compile(r"add\s+column\s+(?:if\s+not\s+exists\s+)?(?P<name>[a-z_][a-z0-9_]*)", re.I)
RLS = re.compile(r"alter\s+table\s+(?:public\.)?(?P<table>[a-z_][a-z0-9_]*)\s+enable\s+row\s+level\s+security", re.I)
CHECK = re.compile(r"check\s*\((?P<definition>[^;]+?)\)", re.I)


def _split_definitions(body: str) -> list[str]:
    parts, start, depth, quote = [], 0, 0, False
    for i, char in enumerate(body):
        if char == "'":
            quote = not quote
        elif not quote:
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
            elif char == "," and depth == 0:
                parts.append(body[start:i].strip())
                start = i + 1
    parts.append(body[start:].strip())
    return [part for part in parts if part]


def _schema_from_sql(sql: str) -> tuple[dict[str, set[str]], dict[str, set[str]], set[str]]:
    tables: dict[str, set[str]] = {}
    checks: dict[str, set[str]] = {}
    rls_tables = {m.group("table").lower() for m in RLS.finditer(sql)}
    for match in CREATE_TABLE.finditer(sql):
        table = match.group("table").lower()
        tables.setdefault(table, set())
        checks.setdefault(table, set())
        for definition in _split_definitions(match.group("body")):
            col = COLUMN.match(definition)
            if col:
                tables[table].add(col.group("name").lower())
            if re.match(r"^(?:constraint\s+\w+\s+)?check\b", definition, re.I):
                checks[table].add(re.sub(r"\s+", " ", definition.lower()))
    for match in ALTER_TABLE.finditer(sql):
        table = match.group("table").lower()
        tables.setdefault(table, set())
        checks.setdefault(table, set())
        for col in ADD_COLUMN.finditer(match.group("actions")):
            tables[table].add(col.group("name").lower())
        checks[table].update(re.sub(r"\s+", " ", c.group(0).lower()) for c in CHECK.finditer(match.group("actions")))
    return tables, checks, rls_tables


def audit(directory: Path, connection_string: str | None = None) -> dict:
    errors: list[str] = []
    warnings: list[str] = []
    files = sorted((p for p in directory.glob("*.sql") if MIGRATION_FILE.match(p.name)), key=lambda p: p.name)
    if not files:
        errors.append(f"no numbered migration files found in {directory}")

    # The agency migration series uses YYYYMMDDNNNN; fail closed on gaps in each series.
    series: dict[str, list[int]] = {}
    for path in files:
        match = MIGRATION_FILE.match(path.name)
        assert match
        version = match.group("version")
        if len(version) == 12:
            series.setdefault(version[:8], []).append(int(version[8:]))
    for prefix, numbers in series.items():
        expected = list(range(1, max(numbers) + 1))
        if sorted(numbers) != expected:
            missing = sorted(set(expected) - set(numbers))
            errors.append(f"migration sequence {prefix} has missing sequence numbers: {missing}")

    migrations = []
    expected_columns: dict[str, set[str]] = {}
    expected_checks: dict[str, set[str]] = {}
    expected_rls: set[str] = set()
    for path in files:
        match = MIGRATION_FILE.match(path.name)
        assert match
        sql = path.read_text(encoding="utf-8")
        tables, checks, rls = _schema_from_sql(sql)
        migrations.append({"version": match.group("version"), "name": match.group("name"), "file": path.name})
        for table, columns in tables.items():
            expected_columns.setdefault(table, set()).update(columns)
        for table, constraints in checks.items():
            expected_checks.setdefault(table, set()).update(constraints)
        expected_rls.update(rls)

    # Guard the queue contract explicitly; these are the fields consumed by the dispatcher.
    queue_columns = {
        "recipient_email", "subject", "body_text", "text", "body_html", "html",
        "metadata", "source", "priority_score", "scheduled_at",
    }
    if "outbound_delivery_ledger" in expected_columns:
        missing = queue_columns - expected_columns["outbound_delivery_ledger"]
        if missing:
            errors.append("outbound_delivery_ledger migration definitions missing columns: " + ", ".join(sorted(missing)))
    else:
        errors.append("outbound_delivery_ledger is not defined by the migration corpus")

    remote = None
    if connection_string:
        try:
            import psycopg
        except ImportError:
            errors.append("live audit requested but psycopg is not installed")
        else:
            with psycopg.connect(connection_string) as conn:
                with conn.cursor() as cur:
                    cur.execute("select version, name from supabase_migrations.schema_migrations")
                    applied = {(str(v), str(n)) for v, n in cur.fetchall()}
                    applied_versions = {v for v, _ in applied}
                    applied_names = {n for _, n in applied}
                    missing_migrations = []
                    for migration in migrations:
                        version, name = migration["version"], migration["name"]
                        # Supabase CLI may normalize the timestamp separately; accept an exact slug match.
                        if version not in applied_versions and not any(
                            applied_name == name or applied_name.startswith(name + "_") or name.startswith(applied_name + "_")
                            for applied_name in applied_names
                        ):
                            missing_migrations.append(migration["file"])
                    for missing in missing_migrations:
                        errors.append(f"migration not recorded as applied in Supabase history: {missing}")

                    cur.execute("""
                        select table_name, column_name
                        from information_schema.columns
                        where table_schema = 'public'
                    """)
                    live_columns: dict[str, set[str]] = {}
                    for table, column in cur.fetchall():
                        live_columns.setdefault(table, set()).add(column)
                    for table, columns in expected_columns.items():
                        if table not in live_columns:
                            errors.append(f"live table missing: public.{table}")
                            continue
                        for column in sorted(columns - live_columns[table]):
                            errors.append(f"live column missing: public.{table}.{column}")

                    cur.execute("""
                        select c.relname, pg_get_constraintdef(k.oid)
                        from pg_constraint k join pg_class c on c.oid = k.conrelid
                        join pg_namespace n on n.oid = c.relnamespace
                        where n.nspname = 'public' and k.contype = 'c'
                    """)
                    live_checks: dict[str, list[str]] = {}
                    for table, definition in cur.fetchall():
                        live_checks.setdefault(table, []).append(re.sub(r"\s+", " ", definition.lower()))
                    queue_check = " ".join(live_checks.get("outbound_delivery_ledger", []))
                    if not all(status in queue_check for status in ("queued", "claimed", "sent", "delivered", "hard_bounced", "complained", "failed")):
                        errors.append("live outbound_delivery_ledger status constraint does not include the complete QUEUED delivery lifecycle")

                    cur.execute("""
                        select c.relname, c.relrowsecurity
                        from pg_class c join pg_namespace n on n.oid = c.relnamespace
                        where n.nspname = 'public' and c.relkind = 'r'
                    """)
                    live_rls = {table for table, enabled in cur.fetchall() if enabled}
                    for table in sorted(expected_rls - live_rls):
                        errors.append(f"live RLS is not enabled: public.{table}")
                    remote = {
                        "applied_migration_count": len(applied),
                        "checked_migration_count": len(migrations),
                        "missing_migrations": missing_migrations,
                        "queue_columns_present": sorted(queue_columns & live_columns.get("outbound_delivery_ledger", set())),
                        "queue_status_constraint": queue_check,
                    }

    return {
        "ok": not errors,
        "errors": errors,
        "warnings": warnings,
        "migrations_found": [m["file"] for m in migrations],
        "migration_count": len(migrations),
        "tables": sorted(expected_columns),
        "rls_tables": sorted(expected_rls),
        "remote": remote,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=Path(__file__).resolve().parents[1] / "supabase" / "migrations")
    parser.add_argument("--database-url", default=None, help="Optional Postgres connection string for live Supabase verification")
    args = parser.parse_args()
    result = audit(args.directory, args.database_url)
    print("MIGRATION AUDIT:", "PASS" if result["ok"] else "FAIL")
    for key in ("migration_count", "migrations_found", "tables", "rls_tables", "remote", "warnings", "errors"):
        print(f"{key}: {result[key]}")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
