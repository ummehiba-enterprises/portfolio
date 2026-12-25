from pathlib import Path
import json

from core.pricing_engine import quote, quote_range

EXPECTED = {
    "starter": (1000, 1500),
    "growth": (2000, 3500),
    "professional": (1800, 3000),
    "automation": (2500, 4500),
    "enterprise": (4000, 7000),
    "custom": (5000, None),
}


def test_pricing_engine_matches_published_six_tier_ranges():
    for tier, expected in EXPECTED.items():
        assert quote_range(tier) == expected
        low, high = expected
        assert quote(tier) == low
        sprint = quote_range(tier, sprint=True)
        assert sprint == (int(low * 1.25), int(high * 1.25) if high is not None else None)


def test_site_displays_the_same_six_tier_ranges():
    site = (Path(__file__).resolve().parents[1] / "app/components/site.tsx").read_text()
    for label, low, high in [
        ("Custom Web Platform MVP", 1000, 1500),
        ("Full-Stack SaaS Platform", 2000, 3500),
        ("Autonomous AI Agent Suite", 1800, 3000),
        ("Enterprise Workflow Automation", 2500, 4500),
        ("Multi-Agent Autonomous Operations", 4000, 7000),
        ("Custom Enterprise Architecture", 5000, None),
    ]:
        expected = f'name:"{label}",low:{low},high:{str(high).lower() if high is None else high}'
        assert expected in site


def test_cold_email_copy_uses_published_floor_and_scope_ranges():
    source = (Path(__file__).resolve().parents[1] / "core/sales_orchestrator.py").read_text()
    assert "Our projects start from $1,000 USD." in source
    assert "standard delivery is {standard}; a priority sprint is {priority} (1.25×)" in source
    assert "$349" not in source and "$549" not in source
