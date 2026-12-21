"""Unified six-tier pricing; JSON data is the single source of tier amounts."""
import json
from pathlib import Path

DATA = json.loads((Path(__file__).resolve().parents[1] / "lib" / "pricing_tiers.json").read_text())
TIERS = {item["key"]: item for item in DATA["tiers"]}

def quote(tier: str, sprint: bool = False) -> int:
    if tier not in TIERS:
        raise ValueError("unknown pricing tier")
    base = max(DATA["minimum_usd"], int(TIERS[tier]["price_usd"]))
    return int(base * (DATA["sprint_multiplier"] if sprint else 1))
