# Operations and safety

This repository is a clean-room bootstrap, not recovered legacy source. Review all code before production use.

- Keep ENABLE_AUTONOMOUS_OUTREACH=false.
- No production credentials are used in CI.
- Provider adapters, MX resolver, Svix verifier and CRM persistence are injected interfaces.
- CI workflows share concurrency group ci with cancel-in-progress false.
- GitHub does not provide a strict per-commit 60-second server-side cooldown. Automated operators must batch commits and wait at least 60 seconds between pushes.
- CI_OFFLINE is a declaration, not a network sandbox. Add socket/SMTP denial tests and runner-level egress controls before claiming full isolation.
- Bounce circuit breaker and idempotency store are in-memory reference implementations; production requires durable atomic storage.
- Review Supabase migrations in a non-production project before deployment.
- Legal pages are starter copy and require jurisdiction-specific legal review.
