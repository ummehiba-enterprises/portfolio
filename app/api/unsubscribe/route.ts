import { createHash, createHmac, timingSafeEqual } from "node:crypto";
import { NextRequest, NextResponse } from "next/server";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const noStore = { "Cache-Control": "no-store, max-age=0", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer" };
const secret = () => process.env.UNSUBSCRIBE_HMAC_SECRET || "";
const canonicalize = (value: string) => value.trim().toLowerCase();
const validEmail = (value: string) => value.length <= 254 && /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(value);
const tokenFor = (email: string) => createHmac("sha256", secret()).update(canonicalize(email)).digest("hex");

function authorized(email: string, token: string): boolean {
  if (!secret() || Buffer.byteLength(secret()) < 32 || !validEmail(email) || !/^[a-f0-9]{64}$/i.test(token)) return false;
  const expected = Buffer.from(tokenFor(email), "hex");
  const supplied = Buffer.from(token, "hex");
  return expected.length === supplied.length && timingSafeEqual(expected, supplied);
}

function page(title: string, message: string, form = "") {
  const safeTitle = title.replace(/[&<>"]/g, c => ({ "&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;" }[c]!));
  const safeMessage = message.replace(/[&<>"]/g, c => ({ "&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;" }[c]!));
  const html = `<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex,nofollow"><title>${safeTitle}</title><style>body{margin:0;min-height:100vh;display:grid;place-items:center;background:#f3f5f8;color:#172033;font:16px/1.5 system-ui;padding:20px;box-sizing:border-box}.card{width:min(100%,520px);background:white;border:1px solid #e1e6ed;border-radius:16px;padding:32px;box-shadow:0 16px 48px #17203312}h1{font-size:26px;line-height:1.2}p{color:#536176}button{width:100%;padding:14px;border:0;border-radius:9px;background:#172033;color:white;font-weight:700;font-size:16px;cursor:pointer}</style></head><body><main class="card"><h1>${safeTitle}</h1><p>${safeMessage}</p>${form}</main></body></html>`;
  return new NextResponse(html, { status: 200, headers: { ...noStore, "Content-Type": "text/html; charset=utf-8", "X-Frame-Options": "DENY" } });
}

async function record(emailInput: string, token: string, source: string) {
  const email = canonicalize(emailInput);
  if (!authorized(email, token)) return { ok: false as const, status: 403 };
  const base = process.env.SUPABASE_URL?.replace(/\/$/, "");
  const key = process.env.SUPABASE_SERVICE_ROLE_KEY;
  if (!base || !key) return { ok: false as const, status: 503 };
  const hash = createHash("sha256").update(email).digest("hex");
  try {
    const response = await fetch(`${base}/rest/v1/suppression_list?on_conflict=canonical_email`, {
      method: "POST",
      headers: { apikey: key, Authorization: `Bearer ${key}`, "Content-Type": "application/json", Prefer: "resolution=ignore-duplicates,return=minimal" },
      body: JSON.stringify({ canonical_email: email, email_hash: hash, reason: "UNSUBSCRIBE", source }),
      cache: "no-store",
    });
    return response.ok ? { ok: true as const, status: 200 } : { ok: false as const, status: 503 };
  } catch {
    return { ok: false as const, status: 503 };
  }
}

export async function GET(request: NextRequest) {
  const email = request.nextUrl.searchParams.get("email") || "";
  const token = request.nextUrl.searchParams.get("token") || "";
  if (!authorized(canonicalize(email), token)) return page("Unsubscribe link invalid", "This link is invalid or expired. No changes were made.");
  const form = `<form method="post" action="/api/unsubscribe"><input type="hidden" name="email" value="${canonicalize(email).replace(/&/g, "&amp;").replace(/"/g, "&quot;")}"><input type="hidden" name="token" value="${token}"><button type="submit">Confirm unsubscribe</button></form>`;
  // GET only displays a confirmation page; mailbox security scanners must not unsubscribe users.
  return page("Confirm your unsubscribe", "Confirm below to stop future marketing emails from Ummehiba Enterprises.", form);
}

export async function POST(request: NextRequest) {
  let email = "", token = "", source = "RFC8058_ONE_CLICK";
  const contentType = request.headers.get("content-type") || "";
  try {
    if (contentType.includes("application/json")) {
      const body = await request.json() as Record<string, unknown>;
      email = typeof body.email === "string" ? body.email : "";
      token = typeof body.token === "string" ? body.token : "";
      source = body.source === "STOP_WEBHOOK" ? "STOP_WEBHOOK" : source;
    } else {
      const form = await request.formData();
      email = String(form.get("email") || "");
      token = String(form.get("token") || "");
      if (!email && !token) {
        const raw = await request.text();
        const parsed = new URLSearchParams(raw);
        email = parsed.get("email") || "";
        token = parsed.get("token") || "";
      }
    }
  } catch {
    return NextResponse.json({ ok: false, error: "Invalid unsubscribe request." }, { status: 400, headers: noStore });
  }
  // RFC 8058 POSTs commonly carry only List-Unsubscribe=One-Click; use signed URL params.\n  if (!email) email = request.nextUrl.searchParams.get("email") || "";\n  if (!token) token = request.nextUrl.searchParams.get("token") || "";\n  // Signed STOP webhooks may authenticate the exact raw payload with X-STOP-Signature.
  if (source === "STOP_WEBHOOK") {
    const signature = request.headers.get("x-stop-signature") || "";
    const body = JSON.stringify({ email, token, source });
    const expected = createHmac("sha256", secret()).update(body).digest();
    let actual: Buffer;
    try { actual = Buffer.from(signature, "hex"); } catch { actual = Buffer.alloc(0); }
    if (!secret() || expected.length !== actual.length || !timingSafeEqual(expected, actual)) {
      return NextResponse.json({ ok: false, error: "Invalid STOP webhook signature." }, { status: 403, headers: noStore });
    }
  }
  const result = await record(email, token, source);
  if (!result.ok) return NextResponse.json({ ok: false, error: result.status === 403 ? "Invalid unsubscribe token." : "Unsubscribe service temporarily unavailable." }, { status: result.status, headers: noStore });
  if (contentType.includes("application/json") || request.headers.get("accept")?.includes("application/json")) {
    return NextResponse.json({ ok: true, message: "You have been unsubscribed." }, { status: 200, headers: noStore });
  }
  return page("You are unsubscribed", "Your email address has been added to our suppression list. No further marketing emails will be sent.");
}
