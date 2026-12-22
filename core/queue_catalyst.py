"""Agent 10: public-source queue catalyst.

The catalyst never stores invented mailbox addresses. It turns public directory
results into candidates; the existing crawler, DNS MX, suppression, ledger,
pricing, jurisdiction and Supabase staging gates remain authoritative.
"""
from __future__ import annotations


class QueueCatalyst:
    name = "Catalyst"
    minimum_dispatch_candidates = 2

    def prime(self, engine, stage_results) -> dict:
        before = 0
        try:
            before = len(getattr(engine, "_catalyst_staged_hashes", []))
            public_targets = engine._catalog_results()
            stage_results(public_targets)
            after = len(getattr(engine, "_catalyst_staged_hashes", []))
            return {"activated": True, "targets_seen": len(public_targets),
                    "staged": max(0, after - before)}
        except Exception as exc:
            return {"activated": True, "targets_seen": 0, "staged": 0,
                    "error": type(exc).__name__}
