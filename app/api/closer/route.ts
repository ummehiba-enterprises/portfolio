import { createHash, createHmac, timingSafeEqual, randomUUID } from "node:crypto";
import { NextRequest, NextResponse } from "next/server";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const MIN_USD = 1000;
const SPRINT_MULTIPLIER = 1.25;
const MAX_DISCOUNT = 10;
const TIERS = [
  { key: "starter", label: "Custom Web Platform MVP", price: 1000 },
  { key: "growth", label: "Full-Stack SaaS Platform", price: 1800 },
  { key: "professional", label: "Autonomous AI Agent Suite", price: 2500 },
  { key: "automation", label: "Enterprise Workflow Automation", price: 3500 },
  { key: "enterprise", label: "Multi-Agent Autonomous Operations", price: 5000 },
  { key: "custom", label: "Custom Enterprise Architecture", price: 5000 },
] as const;

type Intent = "INTERESTED" | "TECHNICAL_OBJECTION" | "PRICING_NEGOTIATION" | "SCOPE_REQUEST" | "OPT_OUT";
type Inbound = { provider?: string; provider_event_id?: string; from?: string; subject?: string; text?: string; received_at?: string; lead?: { company?: string; tier_key?: string; source_lead_id?: string; deal_lock?: boolean; sprint?: boolean; discount_percent?: number } };

function json(status: number, body: Record<string, unknown>) {
  return NextResponse.json(body, { status, headers: { "Cache-Control": "no-store" } });
}
function canonicalEmail(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const email = value.trim().toLowerCase();
  return email.length <= 254 && /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email) ? email : null;
}
function classify(text: string): Intent {
  if (/\b(stop|unsubscribe|remove me|do not contact|don't contact|opt.?out)\b/i.test(text)) return "OPT_OUT";
  if (/\b(scope|deliverable|requirements|specification|what is included)\b/i.test(text)) return "SCOPE_REQUEST";
  if (/\b(price|pricing|budget|discount|cheaper|cost|quote|afford|sprint)\b/i.test(text)) return "PRICING_NEGOTIATION";
  if (/\b(api|integration|security|technical|architecture|stack|latency|deployment|feature|how would)\b/i.test(text)) return "TECHNICAL_OBJECTION";
  return "INTERESTED";
}
function timingSafeHexEqual(a: string, b: string): boolean {
  if (!/^[a-f0-9]{64}$/i.test(a) || !/^[a-f0-9]{64}$/i.test(b)) return false;
  const left = Buffer.from(a, "hex"), right = Buffer.from(b, "hex");
  return left.length === right.length && timingSafeEqual(left, right);
}
function verifyInternal(raw: string, request: NextRequest, secret: string): boolean {
  const timestamp = request.headers.get("x-ummehiba-timestamp") ?? "";
  const supplied = request.headers.get("x-ummehiba-signature") ?? "";
  if (!/^\d{10}$/.test(timestamp)) return false;
  const age = Math.abs(Math.floor(Date.now() / 1000) - Number(timestamp));
  if (age > 300) return false;
  const expected = createHmac("sha256", secret).update(timestamp + "." + raw).digest("hex");
  return timingSafeHexEqual(expected, supplied);
}
function makeApprovalToken(payload: { deal_id: string; company: string; tier: string; amount: number; exp: number }, secret: string): string {
  const body = Buffer.from(JSON.stringify(payload)).toString("base64url");
  const signature = createHmac("sha256", secret).update(body, "ascii").digest("base64url");
  return body + "." + signature;
}
async function supabase(table: string, method: string, body: unknown, query = ""): Promise<Response> {
  const url = process.env.SUPABASE_URL, key = process.env.SUPABASE_SERVICE_ROLE_KEY;
  if (!url || !key) throw new Error("Supabase service credentials are not configured");
  return fetch(`${url.replace(/\/$/, "")}/rest/v1/${table}${query}`, {
    method, headers: { apikey: key, Authorization: `Bearer ${key}`, "Content-Type": "application/json", Prefer: "return=representation" },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }), cache: "no-store", signal: AbortSignal.timeout(10000),
  });
}
async function notifyDiscord(company: string, intent: Intent, tier: string, amount: number, approvalUrl: string | null) {
  const webhook = process.env.DISCORD_DEAL_WEBHOOK_URL;
  if (!webhook) return "NOT_CONFIGURED";
  const response = await fetch(webhook, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ username: "Ummehiba Deal Room", embeds: [{
      title: "New client conversation — " + intent, color: 3447003,
      fields: [{ name: "Company", value: company.slice(0, 256), inline: true }, { name: "Scope", value: tier, inline: true },
        { name: "Quote", value: "$" + amount.toFixed(2), inline: true },
        ...(approvalUrl ? [{ name: "48h approval", value: approvalUrl.slice(0, 1000) }] : [])],
      timestamp: new Date().toISOString(), footer: { text: "Ummehiba Enterprises • Deal Room" },
    }] }), cache: "no-store", signal: AbortSignal.timeout(8000),
  });
  if (!response.ok) throw new Error("Discord Deal Room dispatch failed");
  return "SENT";
}

export async function POST(request: NextRequest): Promise<NextResponse> {
  const raw = await request.text();
  if (raw.length > 100000) return json(413, { ok: false, error: "Payload too large." });
  const secret = process.env.DEAL_APPROVAL_HMAC_SECRET ?? process.env.CLOSER_ENGINE_INTERNAL_HMAC_SECRET;
  if (!secret || Buffer.byteLength(secret) < 32 || !verifyInternal(raw, request, secret)) return json(401, { ok: false, error: "Invalid internal signature." });
  let input: Inbound;
  try { input = JSON.parse(raw) as Inbound; } catch { return json(400, { ok: false, error: "Invalid JSON." }); }
  const email = canonicalEmail(input.from);
  const eventId = typeof input.provider_event_id === "string" ? input.provider_event_id.slice(0, 200) : "";
  const message = (String(input.subject ?? "") + "\n" + String(input.text ?? "")).slice(0, 50000);
  if (!email || !eventId || !message.trim()) return json(400, { ok: false, error: "Sender, provider event ID and message are required." });

  const intent = classify(message);
  const emailHash = createHash("sha256").update(email).digest("hex");
  if (intent === "OPT_OUT") {
    try {
      const response = await supabase("suppression_list", "POST", {
        canonical_email: email, email_hash: emailHash, reason: "INBOUND_OPT_OUT", source: "NATIVE_CLOSER",
      }, "?on_conflict=canonical_email");
      if (!response.ok) throw new Error("suppression persistence failed");
      return json(200, { ok: true, intent, status: "SUPPRESSED" });
    } catch { return json(503, { ok: false, error: "Opt-out could not be persisted; no further processing occurred." }); }
  }

  const tierKey = input.lead?.tier_key ?? "professional";
  const tier = TIERS.find((item) => item.key === tierKey);
  if (!tier) return json(422, { ok: false, error: "Unknown pricing tier." });
  const discount = Number(input.lead?.discount_percent ?? 0);
  if (!Number.isFinite(discount) || discount < 0 || discount > MAX_DISCOUNT) return json(422, { ok: false, error: "Discount exceeds the 10% autonomous cap." });
  const sprint = Boolean(input.lead?.sprint) || /\b(sprint|accelerated|rush|fast-track)\b/i.test(message);
  const baseAmount = Math.max(MIN_USD, tier.price);
  const sprintAmount = sprint ? Math.round(baseAmount * SPRINT_MULTIPLIER * 100) / 100 : baseAmount;
  const amount = Math.round(sprintAmount * (1 - discount / 100) * 100) / 100;
  if (amount < MIN_USD) return json(422, { ok: false, error: "Quote cannot be below the $1,000 minimum." });

  const company = String(input.lead?.company ?? email).slice(0, 200);
  const dealId = randomUUID();
  const dealLock = Boolean(input.lead?.deal_lock);
  const approvalSecret = process.env.DEAL_APPROVAL_HMAC_SECRET;
  const publicUrl = process.env.PUBLIC_SITE_URL ?? (process.env.VERCEL_URL ? "https://" + process.env.VERCEL_URL : request.nextUrl.origin);
  const exp = Math.floor(Date.now() / 1000) + 48 * 3600;
  const approvalToken = dealLock && approvalSecret && Buffer.byteLength(approvalSecret) >= 32
    ? makeApprovalToken({ deal_id: dealId, company, tier: tier.label, amount, exp }, approvalSecret) : null;
  const approvalUrl = approvalToken ? publicUrl.replace(/\/$/, "") + "/api/approve-deal?token=" + approvalToken : null;
  const status = dealLock ? "DEAL_LOCKED" : "PROPOSAL_SENT";

  try {
    const event = await supabase("closer_reply_events", "POST", {
      provider_event_id: eventId, client_email: email, intent, message_hash: createHash("sha256").update(message).digest("hex"), outcome: "PROCESSED",
    }, "?on_conflict=provider_event_id");
    if (!event.ok) throw new Error("reply event persistence failed");

    const deal = await supabase("closer_deals", "POST", {
      id: dealId, source_lead_id: input.lead?.source_lead_id ?? null, company, client_email: email,
      tier_key: tier.key, tier_label: tier.label, base_amount_usd: baseAmount, final_amount_usd: amount,
      sprint, discount_percent: discount, status, approval_token_hash: approvalToken ? createHash("sha256").update(approvalToken).digest("hex") : null,
      approval_expires_at: approvalToken ? new Date(exp * 1000).toISOString() : null,
    });
    if (!deal.ok) throw new Error("deal persistence failed");

    const responseSubject = "Your Ummehiba project scope proposal";
    const responseText = [
      "Hello " + company + ",",
      "",
      "Thank you for your reply. Based on our conversation, the proposed scope is " + tier.label + ".",
      "Investment: $" + amount.toFixed(2) + (sprint ? " (accelerated sprint)." : "."),
      approvalUrl ? "Review the secure proposal: " + approvalUrl : "",
      "",
      "Reply to this email if you would like to clarify scope or next steps.",
      "Ummehiba Enterprises",
      "71-75 Shelton Street, Covent Garden, London, WC2H 9JQ, United Kingdom",
      "This is an advertisement from Ummehiba Enterprises",
      "Reply STOP to opt out",
    ].filter(Boolean).join("\\n");
    const escapeHtml = (value: string) => value.replace(/[&<>"']/g, (char) => ({ "&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;" })[char] ?? char);
    const responseHtml = "<p>" + responseText.split("\\n\\n").map((part) => escapeHtml(part).replace(/\\n/g, "<br>")).join("</p><p>") + "</p>";
    const queued = await supabase("outbound_delivery_ledger", "POST", {
      run_id: "closer:" + eventId, campaign_key: "closer:" + eventId,
      recipient_email: email, recipient_hash: emailHash, subject: responseSubject,
      text: responseText, html: responseHtml, status: "QUEUED", provider: "RESEND", source: "CLOSER_AUTO_REPLY",
      provider_message_id: null, created_at: new Date().toISOString(),
      metadata: { provider_event_id: eventId, intent, company, tier: tier.label, base_amount_usd: baseAmount, sprint_amount_usd: sprintAmount, final_amount_usd: amount, approval_url: approvalUrl },
    });
    if (!queued.ok) throw new Error("response email queue persistence failed");

    const discord = await notifyDiscord(company, intent, tier.label, amount, approvalUrl);
    return json(202, { ok: true, intent, status, deal_id: dealId, pricing: { tier: tier.label, base_amount_usd: baseAmount, sprint_amount_usd: sprintAmount, final_amount_usd: amount, sprint, discount_percent: discount }, approval_url: approvalUrl, response_queue: "QUEUED", discord });
  } catch (error) {
    return json(503, { ok: false, error: error instanceof Error ? error.message : "Closer processing failed." });
  }
}
