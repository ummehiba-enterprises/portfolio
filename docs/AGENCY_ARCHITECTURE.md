# Agency Operational Architecture

## Sender identity
The outbound sender identity is permanently bound to:
- Primary Gmail account: `ummehiba290@gmail.com`
- Agency identity: `contact@ummehiba.agency`
- Runtime configuration names: `GMAIL_USER` and `SENDER_EMAIL`

The GitHub organization and repository are code-hosting infrastructure only. They are not sender identities. Never infer sender identity from the repository owner. Credentials must be supplied through an approved secret store and must never be committed. Outbound dispatch remains disabled unless separately authorized.

## Five-agent separation
The operational pipeline preserves these distinct responsibilities and order:
1. Hunter — identifies candidate businesses and sources.
2. Scraper — gathers and structures public business evidence.
3. Strategist — qualifies evidence, scope, risks and proposed approach.
4. Copywriter — drafts approved, personalized communications.
5. Closer — handles replies, negotiation, deal approval and payment handoff.

Each stage consumes the preceding stage's structured output. No role may silently assume another role's approval authority. Missing agent health/evidence is DEGRADED, never HEALTHY.

## Safety
CI must remain offline: no real email, webhooks, Discord dispatch, CRM mutation or payment action. Runtime credentials are not available to test jobs.
