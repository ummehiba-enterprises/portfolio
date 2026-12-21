# Production Activation Runbook (Controlled Sign-Off)

## Purpose and hard safety boundary

This document is an operational checklist, not authorization to activate autonomous outreach. The production default remains `ENABLE_AUTONOMOUS_OUTREACH=false`. No operator may flip it to true based solely on a green CI run or this document. Written approval from the business owner, legal/compliance review, and a separate change record are required.

Permanent sender identity: `ummehiba290@gmail.com` / `contact@ummehiba.agency`.
Five-agent order is fixed: Hunter -> Scraper -> Strategist -> Copywriter -> Closer.
CI and simulation must use fixture data and mocked transports. Never use production secrets in CI.

## 1. Pre-activation prerequisites

- [ ] Confirm the deployed commit is the approved, reviewed `main` SHA; record deployment ID and rollback target.
- [ ] Run `python scripts/verify_migrations.py`; archive stdout and resolve every error and warning. The verifier is static only; it does not connect to Supabase.
- [ ] Review all four migrations in order (0001 through 0004) against the actual production schema and Supabase migration history. Confirm 0001 exists under the exact expected filename. Do not assume a local SQL file was applied.
- [ ] Apply migrations through the approved Supabase migration workflow with a reviewed backup/restore plan. Verify resulting tables, indexes, foreign keys, RLS, grants, and policies using read-only SQL. Confirm service-role credentials are never exposed to browser clients.
- [ ] Confirm database point-in-time recovery/backup availability and test restoration in a non-production project.
- [ ] Verify all required environment variables in the deployment secret manager: GMAIL_USER, GMAIL_APP_PASSWORD, RESEND_API_KEY, RESEND_WEBHOOK_SECRET, NOWPAYMENTS_API_KEY, NOWPAYMENTS_IPN_SECRET, DEAL_APPROVAL_HMAC_SECRET (at least 32 random bytes), DISCORD_BOSS_WEBHOOK, DEAL_LOCK_WEBHOOK, BUSINESS_POSTAL_ADDRESS. Never paste secret values into tickets or logs.
- [ ] Run the preflight validator against a protected environment snapshot. Require all secret checks valid, circuit breaker CLOSED with hard-bounce rate below 2%, rolling 24h cap <=24, <=2 new messages/run, and >=120 seconds between dispatches.
- [ ] Confirm suppression lists, right-to-be-forgotten workflows, sanctions screening provider/source and update timestamp, jurisdiction rules, LIA records, and unsubscribe processing have been reviewed by qualified counsel.
- [ ] Confirm the actual production sender/domain alignment and opt-out handling before any commercial email is considered.

## 2. Email domain authentication

- [ ] Publish provider-issued SPF records without creating multiple SPF TXT records.
- [ ] Enable DKIM using the exact provider-issued selectors and verify signatures on test messages to controlled mailboxes.
- [ ] Publish DMARC initially with an agreed monitoring policy; review aggregate reports and alignment for the visible From domain.
- [ ] Verify envelope sender/return-path alignment, TLS, bounce and complaint webhooks, unsubscribe endpoint behavior, and suppression propagation.
- [ ] Do not send to scraped or unverified recipients as a deliverability test.

## 3. Webhook and payment verification

- [ ] Configure Resend event endpoint over HTTPS; validate provider signature, timestamp/replay window, event idempotency, and durable event logging.
- [ ] Configure NOWPayments IPN endpoint over HTTPS; verify the provider's documented signature algorithm against the raw request body, reject invalid signatures, validate merchant/order/amount/currency/status, and enforce idempotent settlement.
- [ ] Keep payment states monotonic; only a verified terminal success event may transition a payment to PAID_CONFIRMED.
- [ ] Test all webhooks in provider sandbox with replay, duplicate, malformed, stale, wrong-amount, wrong-currency, and forged-signature fixtures before production credentials are enabled.
- [ ] Keep the deal-approval HMAC secret independent from webhook secrets; rotate with a documented overlap procedure.

## 4. Controlled operational activation

1. Confirm owner, engineering operator, compliance reviewer, and incident contact are available.
2. Verify `ENABLE_AUTONOMOUS_OUTREACH=false` and confirm no scheduled workflow can override it.
3. Run the deterministic lifecycle suite and all three CI workflows on the exact release candidate.
4. Run a production read-only health check; verify no pending DLQ items are untriaged and circuit breaker/pacing state is healthy.
5. Run a complete sandbox transaction using non-production payment credentials and controlled test inboxes.
6. Obtain explicit written approval for each capability separately: outbound email, Discord alerts, CRM writes, and payment settlement. Approval for one does not authorize the others.
7. If and only if all approvals are recorded, enable one capability at a time with a named operator watching logs and circuit breakers. Do not enable 24/7 autonomous deal flow as a single unreviewed switch.
8. Keep rate limits conservative; start with a supervised canary, verify unsubscribe/bounce/suppression behavior, then review before any increase.
9. Record activation timestamp, approver, commit SHA, deployment ID, environment, enabled capabilities, and rollback owner.

## 5. Monitoring and stop conditions

Immediately disable the affected capability and keep outreach disabled if any of the following occurs: bounce breaker opens or reaches 2%; complaint spike; unsubscribe failure; duplicate contact; sanctions/compliance uncertainty; invalid/missing LIA; sender identity mismatch; pacing violation; webhook signature/replay failure; payment amount/order mismatch; unexplained state transition; DLQ growth; agent role boundary violation; missing telemetry; or secret exposure.

Review at least: 24h hard-bounce rate, complaint rate, unsubscribe latency, sends/run and rolling 24h sends, last-dispatch interval, lead deduplication collisions, compliance suppressions, webhook signature failures, payment reconciliation, DLQ age/count, and five-agent health.

## 6. Rollback and incident procedure

1. Set `ENABLE_AUTONOMOUS_OUTREACH=false` immediately; pause outbound schedules/workers and revoke any capability-specific dispatch token.
2. Disable affected webhook or integration routes if compromise is suspected; do not delete evidence.
3. Preserve immutable event logs, request IDs, deployment SHA, and relevant redacted traces.
4. Stop payment settlement automation on any signature or reconciliation discrepancy; reconcile with provider dashboard before manual correction.
5. Roll back application deployment to the last verified SHA. Database rollback must use a reviewed forward-fix or tested restore; do not blindly drop tables or reverse destructive migrations.
6. Rotate compromised secrets and verify old credentials are revoked.
7. Reconcile CRM, suppression, payment and audit records before resuming. Require incident owner and compliance approval.

## 7. Sign-off record (must be completed outside CI)

- Release commit / deployment ID:
- Supabase project and migration history evidence:
- Migration audit output:
- SPF / DKIM / DMARC evidence:
- Resend webhook verification evidence:
- NOWPayments sandbox and signature verification evidence:
- Preflight report and 24h bounce/pacing telemetry:
- Legal/compliance reviewer and date:
- Business owner approval and date:
- Capability-specific activation approval:
- Rollback SHA and incident owner:

**Current authorization state: NOT AUTHORIZED.** This runbook does not set secrets, apply migrations, send messages, dispatch Discord notifications, write CRM records, or enable autonomous outreach.
