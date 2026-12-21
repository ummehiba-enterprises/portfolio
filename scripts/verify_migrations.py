#!/usr/bin/env python3
"""Static, offline audit of required Supabase migration SQL files."""
from __future__ import annotations
import argparse, re, sys
from pathlib import Path

REQUIRED = (
 "202612210001_public_contact_rate_limit.sql",
 "202612210002_institutional_memory.sql",
 "202612210003_platform_and_dlq.sql",
 "202612210004_compliance_and_audit.sql",
)
CREATE_TABLE = re.compile(r"create\s+table\s+(if\s+not\s+exists\s+)?(?:public\.)?([a-z_][a-z0-9_]*)", re.I)
CREATE_INDEX = re.compile(r"create\s+(unique\s+)?index\s+(if\s+not\s+exists\s+)?", re.I)
REFERENCES = re.compile(r"references\s+(?:public\.)?([a-z_][a-z0-9_]*)", re.I)
RLS = re.compile(r"alter\s+table\s+(?:public\.)?([a-z_][a-z0-9_]*)\s+enable\s+row\s+level\s+security", re.I)

def audit(directory: Path) -> dict:
    errors=[]; warnings=[]; tables=set(); rls=set(); sql_by_name={}
    for name in REQUIRED:
        path=directory/name
        if not path.is_file():
            errors.append(f"missing required migration: {name}")
            continue
        sql=path.read_text(encoding="utf-8")
        sql_by_name[name]=sql
        if not re.search(r"create\s+table\s+if\s+not\s+exists",sql,re.I):
            errors.append(f"{name}: table DDL is not idempotent (CREATE TABLE IF NOT EXISTS missing)")
        if re.search(r"create\s+index\s+(?!if\s+not\s+exists)",sql,re.I):
            errors.append(f"{name}: non-idempotent CREATE INDEX found")
        tables.update(CREATE_TABLE.findall(sql))
        rls.update(RLS.findall(sql))
    # Normalize CREATE_TABLE tuples.
    all_tables={item[-1].lower() if isinstance(item,tuple) else item.lower() for item in tables}
    for name,sql in sql_by_name.items():
        for target in REFERENCES.findall(sql):
            if target.lower() not in all_tables:
                errors.append(f"{name}: foreign key references unknown table {target}")
    expected_rls={"institutional_memory","platform_leads","agent_dead_letter_queue","compliance_audit_logs"}
    for table in sorted(expected_rls-all_tables):
        errors.append(f"expected table missing from migration corpus: {table}")
    for table in sorted(expected_rls-rls):
        errors.append(f"RLS not enabled for {table}")
    # Report whether migrations explicitly declare FKs; absence is a review item, not fabricated success.
    fk_count=sum(len(REFERENCES.findall(sql)) for sql in sql_by_name.values())
    if fk_count==0:
        warnings.append("No FOREIGN KEY REFERENCES clauses found; referential integrity is not enforced by these migrations.")
    return {"ok":not errors,"errors":errors,"warnings":warnings,"tables":sorted(all_tables),"rls_tables":sorted(rls),"foreign_key_count":fk_count,"migrations_found":list(sql_by_name)}

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--directory",type=Path,default=Path(__file__).resolve().parents[1]/"supabase"/"migrations")
    args=parser.parse_args()
    result=audit(args.directory)
    print("MIGRATION AUDIT:", "PASS" if result["ok"] else "FAIL")
    for key in ("migrations_found","tables","rls_tables","foreign_key_count","warnings","errors"):
        print(f"{key}: {result[key]}")
    return 0 if result["ok"] else 1
if __name__=="__main__": sys.exit(main())
