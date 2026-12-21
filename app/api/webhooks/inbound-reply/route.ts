import { createHmac, createHash, timingSafeEqual } from "node:crypto";
import { NextRequest, NextResponse } from "next/server";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const MAX_AGE_SECONDS = 300;
const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

function verifySvix(raw: string, headers: Headers): boolean {
  const secret = process.env.RESEND_INBOUND_WEBHOOK_SECRET;
  const id = headers.get("svix-id") ?? "";
  const timestamp = headers.get("svix-timestamp") ?? "";
  const signature = headers.get("svix-signature") ?? "";
  if (!secret || !id || !/^\d+$/.test(timestamp) || !signature) return false;
  const age = Math.abs(Math.floor(Date.now() / 1000) - Number(timestamp));
  if (!Number.isSafeInteger(age) || age > MAX_AGE_SECONDS) return false;
  try {
    const encodedSecret = secret.startsWith("whsec_") ? secret.slice(6) : secret;
    const key = Buffer.from(encodedSecret, "base64");
    if (!key.length) return false;
    const expected = createHmac("sha256", key).update(id + "." + timestamp + "." + raw).digest();
    return signature.split(" ").some((part) => {
      const [version, encoded] = part.split(",", 2);
      if (version !== "v1" || !encoded) return false;
      const actual = Buffer.from(encoded, "base64");
      return actual.length === expected.length && timingSafeEqual(actual, expected);
    });
  } catch { return false; }
}

function normalizeEmail(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const email = value.trim().toLowerCase();
  return email.length <= 254 && EMAIL_RE.test(email) ? email : null;
}

function extractEmail(payload: Record<string, unknown>): { from: string | null; text: string; subject: string; eventId: string } {
  const data = (payload.data && typeof payload.data === "object" ? payload.data : payload) as Record<string, unknown>;
  const fromValue = data.from ?? data.sender ?? data.email;
  const from = typeof fromValue === "string" ? fromValue.match(/<([^<>]+)>/)?.[1] ?? fromValue : null;
  const text = String(data.text ?? data.text_body ?? data.html ?? data.body ?? "").slice(0, 50000);
  const subject = String(data.subject ?? "").slice(0, 998);
  const eventId = String(payload.id ?? data.email_id ?? "");
  return { from: normalizeEmail(from), text, subject, eventId };
}

async function persistSuppression(email: string, reason: string, source: string): Promise<boolean> {
  const url = process.env.SUPABASE_URL;
  const key = process.env.SUPABASE_SERVICE_ROLE_KEY;
  if (!url || !key) throw new Error("suppression storage unavailable");
  const digest = createHash("sha256").update(email).digest("hex");
  const response = await fetch(`${url.replace(/\/$/, "")}/rest/v1/suppression_list?on_conflict=canonical_email`, {
    method: "POST",
    headers: {
      apikey: key, Authorization: `Bearer ${key}`, "Content-Type": "application/json",
      Prefer: "resolution=ignore-duplicates,return=minimal",
    },
    body: JSON.stringify({ canonical_email: email, email_hash: digest, reason, source }),
    cache: "no-store",
  });
  if (!response.ok) throw new Error("suppression write failed");
  return true;
}

async function forwardToCloser(payload: Record<string, unknown>, event: ReturnType<typeof extractEmail>, origin: string): Promise<boolean> {
  const endpoint = process.env.CLOSER_ENGINE_INTERNAL_URL || new URL("/api/closer", origin).toString();
  const secret = process.env.CLOSER_ENGINE_INTERNAL_HMAC_SECRET || process.env.DEAL_APPROVAL_HMAC_SECRET;
  if (!secret || Buffer.byteLength(secret) < 32) return false;
  const body = JSON.stringify({ provider: "resend", provider_event_id: event.eventId, from: event.from, subject: event.subject, text: event.text, received_at: new Date().toISOString(), payload });
  const timestamp = String(Math.floor(Date.now() / 1000));
  const signature = createHmac("sha256", secret).update(timestamp + "." + body).digest("hex");
  const response = await fetch(endpoint, {
    method: "POST", headers: { "Content-Type": "application/json", "X-Ummehiba-Timestamp": timestamp, "X-Ummehiba-Signature": signature },
    body, cache: "no-store", signal: AbortSignal.timeout(10000),
  });
  return response.ok;
}

function confirmation(status: number, title: string, message: string): NextResponse {
  const safeTitle = title.replace(/[&<>]/g, "");
  const safeMessage = message.replace(/[&<>]/g, "");
  return new NextResponse(`<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex,nofollow"><title>${safeTitle}</title><body style="font:16px system-ui;background:#f3f5f8;color:#172033;display:grid;place-items:center;min-height:100vh;margin:0;padding:20px"><main style="max-width:560px;background:white;padding:32px;border-radius:16px"><h1>${safeTitle}</h1><p>${safeMessage}</p><p>Ummehiba Enterprises</p></main></body></html>`, {
    status, headers: { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY" },
  });
}

export async function POST(request: NextRequest): Promise<NextResponse> {
  const raw = await request.text();
  if (raw.length > 100000 || !verifySvix(raw, request.headers)) return NextResponse.json({ ok: false, error: "Invalid webhook signature." }, { status: 401 });
  let payload: Record<string, unknown>;
  try { payload = JSON.parse(raw) as Record<string, unknown>; } catch { return NextResponse.json({ ok: false, error: "Invalid JSON." }, { status: 400 }); }
  const event = extractEmail(payload);
  if (!event.from || !event.eventId || !event.text) return NextResponse.json({ ok: false, error: "Required inbound fields are missing." }, { status: 400 });
  const content = (event.subject + " " + event.text).toLowerCase();
  if (/\b(stop|unsubscribe|remove me|do not contact|don't contact|opt.?out)\b/.test(content)) {
    try {
      await persistSuppression(event.from, "INBOUND_OPT_OUT", "RESEND_INBOUND_WEBHOOK");
      return NextResponse.json({ ok: true, status: "SUPPRESSED" }, { status: 200 });
    } catch {
      return NextResponse.json({ ok: false, error: "Suppression could not be persisted; processing stopped." }, { status: 503 });
    }
  }
  try {
    if (!await forwardToCloser(payload, event, request.nextUrl.origin)) return NextResponse.json({ ok: false, error: "Closer service is not configured or did not accept the event." }, { status: 503 });
    return NextResponse.json({ ok: true, status: "ROUTED_TO_CLOSER" }, { status: 202 });
  } catch {
    return NextResponse.json({ ok: false, error: "Closer service temporarily unavailable." }, { status: 502 });
  }
}

export async function GET(request: NextRequest): Promise<NextResponse> {
  const token = request.nextUrl.searchParams.get("challenge");
  if (!token) return NextResponse.json({ ok: false, error: "POST signed inbound events to this endpoint." }, { status: 405 });
  return NextResponse.json({ challenge: token });
}
