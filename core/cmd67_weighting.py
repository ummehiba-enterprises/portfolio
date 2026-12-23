"""Install jurisdiction-prioritized discovery without dropping Canadian results."""
from collections import Counter
from core.compliance_matrix import detect_jurisdiction
from core.cmd67_pipeline import US_UK_QUERIES

def install_us_uk_priority(engine):
    original_sources = getattr(engine, "_sources", None)
    if not callable(original_sources):
        import logging
        logging.getLogger(__name__).info("[HUNTER JURISDICTIONS] source prioritization unavailable for injected discovery adapter")
        return engine
    def prioritized_sources():
        import core.hunter_discovery as discovery
        original_queries = discovery.QUERIES
        try:
            discovery.QUERIES = US_UK_QUERIES + tuple(q for q in original_queries if q not in US_UK_QUERIES)
            rows = original_sources()
        finally:
            discovery.QUERIES = original_queries
        grouped = {}
        for row in rows or []:
            grouped.setdefault(detect_jurisdiction(row), []).append(row)
        priority = {"US": 0, "UK": 1, "CA": 2}
        result = [row for region in sorted(grouped, key=lambda key: (priority.get(key, 3), key))
                  for row in grouped[region]]
        print_counts = dict(Counter(detect_jurisdiction(row) for row in rows or []))
        import logging
        logging.getLogger(__name__).info("[HUNTER JURISDICTIONS] %s", print_counts)
        return result
    engine._sources = prioritized_sources
    return engine
