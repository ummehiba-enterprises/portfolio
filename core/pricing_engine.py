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

def quote_range(tier: str, sprint: bool = False) -> tuple[int, int | None]:
    """Return the published low/high USD range, applying the exact sprint multiplier."""
    if tier not in TIERS:
        raise ValueError("unknown pricing tier")
    multiplier = DATA["sprint_multiplier"] if sprint else 1
    item = TIERS[tier]
    low = max(DATA["minimum_usd"], int(item["price_usd"]))
    high = item.get("high_usd")
    return (
        int(low * multiplier),
        int(high * multiplier) if high is not None else None,
    )
