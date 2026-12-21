import re
from pathlib import Path


VALID_TIERS = {
    "Custom Web Platform MVP",
    "Full-Stack SaaS Platform",
    "Autonomous AI Agent Suite",
    "Enterprise Workflow Automation",
    "Multi-Agent Autonomous Operations",
    "Custom Enterprise Architecture",
}


def test_meeting_call_types_map_only_to_standardized_tiers():
    source = Path("app/components/site.tsx").read_text(encoding="utf-8")
    match = re.search(r"const callTypes=\[(.*?)\] as const", source, re.S)
    assert match, "MeetingPage must declare explicit call-type-to-tier mapping"
    tiers = set(re.findall(r'tier:"([^"]+)"', match.group(1)))
    assert tiers
    assert tiers <= VALID_TIERS
    assert "project_tier:selected.tier" in source


def test_all_six_published_schema_tiers_are_present_in_inquiry_api():
    source = Path("app/api/inquiries/route.ts").read_text(encoding="utf-8")
    for tier in VALID_TIERS:
        assert tier in source
