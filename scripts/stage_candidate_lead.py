#!/usr/bin/env python3
"""Stage a JSON candidate lead. This utility never sends email or Discord messages."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from core.outbound_dispatcher import SupabaseREST
from core.sales_orchestrator import stage_candidate_lead


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidate_json", help="Path to an explicitly supplied candidate JSON file")
    args = parser.parse_args()
    candidate = json.loads(Path(args.candidate_json).read_text(encoding="utf-8"))
    db = SupabaseREST(os.environ["SUPABASE_URL"], os.environ["SUPABASE_SERVICE_ROLE_KEY"])
    result = stage_candidate_lead(candidate, db=db, env=dict(os.environ))
    print(json.dumps({k: v for k, v in result.items() if k != "pitch"}, sort_keys=True, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
