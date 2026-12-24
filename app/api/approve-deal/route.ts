import { createHmac, createHash, timingSafeEqual } from "node:crypto";
import { NextRequest, NextResponse } from "next/server";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

type DealPayload = {
  deal_id: string;
  company: string;
  tier: string;
  amount: number;
  exp: number;
};

function verifyToken(token: string): DealPayload | null {
  const secret = process.env.DEAL_APPROVAL_HMAC_SECRET;
  if (!secret || Buffer.byteLength(secret, "utf8") < 32 || !token || token.length > 4096) return null;
  const parts = token.split(".");
  if (parts.length !== 2 || !/^[A-Za-z0-9_-]+$/.test(parts[0]) || !/^[A-Za-z0-9_-]+$/.test(parts[1])) return null;
  try {
    const [body, supplied] = parts;
    const expected = createHmac("sha256", secret).update(body, "ascii").digest();
    const actual = Buffer.from(supplied, "base64url");
    if (actual.length !== expected.length || !timingSafeEqual(actual, expected)) return null;
    const decoded = JSON.parse(Buffer.from(body, "base64url").toString("utf8")) as Partial<DealPayload>;
    if (
      typeof decoded.deal_id !== "string" || !decoded.deal_id ||
      typeof decoded.company !== "string" || !decoded.company ||
      typeof decoded.tier !== "string" || !decoded.tier ||
      typeof decoded.amount !== "number" || !Number.isFinite(decoded.amount) || decoded.amount <= 0 ||
      typeof decoded.exp !== "number" || !Number.isSafeInteger(decoded.exp) ||
      decoded.exp <= Math.floor(Date.now() / 1000)
    ) return null;
    return decoded as DealPayload;
  } catch {
    return null;
  }
}

function escapeHtml(value: string): string {
  return value.replace(/[&<>"']/g, (char) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[char] as string);
}

function htmlPage(title: string, body: string, status = 200): NextResponse {
  const html = `<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex,nofollow"><title>${escapeHtml(title)}</title>
<style>
:root{color-scheme:light}*{box-sizing:border-box}body{margin:0;min-height:100vh;background:#f3f5f8;color:#172033;font:16px/1.5 system-ui,-apple-system,Segoe UI,sans-serif;display:grid;place-items:center;padding:24px}
.card{width:min(100%,560px);background:#fff;border:1px solid #e3e8ef;border-radius:18px;padding:clamp(22px,5vw,36px);box-shadow:0 18px 55px #18243a12}
h1{font-size:clamp(23px,5vw,30px);line-height:1.2;margin:0 0 10px}.muted{color:#637087;margin:0 0 24px}
dl{display:grid;grid-template-columns:minmax(110px,1fr) 1.4fr;gap:12px 18px;margin:0 0 26px}dt{color:#637087}dd{margin:0;font-weight:650;overflow-wrap:anywhere}
button,.payment-link{display:block;width:100%;border:0;border-radius:10px;background:#172033;color:#fff;font-weight:700;font-size:16px;padding:15px;text-align:center;text-decoration:none;cursor:pointer}button:disabled{opacity:.6;cursor:wait}
.notice{margin-top:16px;color:#637087;font-size:14px}.error{color:#a12626}
@media(max-width:420px){body{padding:14px}dl{grid-template-columns:1fr;gap:3px}dd{margin-bottom:10px}}
</style></head><body><main class="card">${body}</main></body></html>`;
  return new NextResponse(html, { status, headers: { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store, max-age=0", "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY" } });
}

export async function GET(request: NextRequest): Promise<NextResponse> {
  const token = request.nextUrl.searchParams.get("token") ?? "";
  if (!token) return htmlPage("Approval link required", '<h1>Approval link required</h1><p class="muted error">This link is missing its approval token. Request a fresh link from the sender.</p>', 400);
  const deal = verifyToken(token);
  if (!deal) return htmlPage("Invalid or expired link", '<h1>Link invalid or expired</h1><p class="muted error">This approval link is invalid, altered, or has expired. No action was taken.</p>', 403);
  // Signed Stage 4 synthetic tokens are probe fixtures, never UUID-backed
  // customer deals. Render a confirmation card without any Supabase lookup.
  if (deal.deal_id.startsWith("STAGE4-SYNTHETIC-") || deal.deal_id.startsWith("STAGE4-")) {
    return htmlPage("Synthetic pilot verified", '<h1>[PILOT PROBE VERIFIED]</h1><p class="muted">This is a synthetic approval-token check only. No customer deal, database row, or payment was created.</p>');
  }
  const expiry = new Date(deal.exp * 1000).toISOString().replace("T", " ").replace(".000Z", " UTC");
  const body = `<h1>Review deal approval</h1><p class="muted">Confirm the deal details below. Opening this page does not approve the deal.</p>
<dl><dt>Deal ID</dt><dd>${escapeHtml(deal.deal_id)}</dd><dt>Company</dt><dd>${escapeHtml(deal.company)}</dd>
<dt>Tier</dt><dd>${escapeHtml(deal.tier)}</dd><dt>Base price</dt><dd>${new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" }).format(deal.amount)}</dd>
<dt>Sprint multiplier price</dt><dd>${new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" }).format(deal.amount * 1.25)}</dd><dt>Expires</dt><dd>${escapeHtml(expiry)}</dd></dl>
<button id="approve" type="button">Approve &amp; Generate Invoice</button><p id="notice" class="notice" role="status">Approval is only recorded after you press the button.</p>
<script>
(() => { const button=document.getElementById("approve"); const notice=document.getElementById("notice");
button.addEventListener("click",async()=>{button.disabled=true;notice.textContent="Submitting approval…";
try{const response=await fetch("/api/approve-deal",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({token:${JSON.stringify(token)}})});
const contentType=response.headers.get("content-type")||"";
let data;
if(contentType.includes("application/json")){data=await response.json();}
else{const html=await response.text();const doc=new DOMParser().parseFromString(html,"text/html");data={ok:response.ok,message:doc.querySelector("h1")?.textContent||"Approval response received."};}
if(!response.ok)throw new Error(data.error||data.message||"Approval could not be recorded.");
notice.textContent=data.message||("Deal approved. Status: "+data.status+". Deal ID: "+data.deal_id);
if(data.invoice_url){const link=document.createElement("a");link.className="payment-link";link.href=data.invoice_url;link.target="_blank";link.rel="noopener noreferrer";link.textContent="Proceed to Crypto Invoice / Payment Link";button.replaceWith(link);}
}catch(error){notice.textContent=error instanceof Error?error.message:"Approval failed.";notice.classList.add("error");button.disabled=false;}});
})();
</script>`;
  return htmlPage("Review deal approval", body);
}

async function createNowPaymentsInvoice(deal: DealPayload): Promise<{ invoiceUrl: string; invoiceId: string; providerResponse: Record<string, unknown> } | null> {
  const apiKey = process.env.NOWPAYMENTS_API_KEY;
  if (!apiKey) return null;
  const response = await fetch("https://api.nowpayments.io/v1/invoice", {
    method: "POST",
    headers: { "x-api-key": apiKey, "Content-Type": "application/json" },
    body: JSON.stringify({
      price_amount: deal.amount,
      price_currency: "usd",
      order_id: deal.deal_id,
      order_description: `Ummehiba Agency - ${deal.tier} Platform Scope`,
      ipn_callback_url: "https://ummehiba-agency-hq.vercel.app/api/nowpayments-ipn",
      success_url: "https://ummehiba-agency-hq.vercel.app/dashboard",
      cancel_url: "https://ummehiba-agency-hq.vercel.app/",
    }),
    cache: "no-store",
  });
  if (!response.ok) throw new Error("NOWPayments invoice request failed.");
  const payload = await response.json() as { invoice_url?: unknown; id?: unknown; invoice_id?: unknown };
  if (typeof payload.invoice_url !== "string") throw new Error("NOWPayments returned no invoice URL.");
  const invoiceId = String(payload.id ?? payload.invoice_id ?? "");
  if (!invoiceId || invoiceId.length > 128) throw new Error("NOWPayments returned no invoice ID.");
  const invoiceUrl = new URL(payload.invoice_url);
  if (invoiceUrl.protocol !== "https:" || invoiceUrl.hostname !== "nowpayments.io") {
    throw new Error("NOWPayments returned an untrusted invoice URL.");
  }
  return { invoiceUrl: invoiceUrl.toString(), invoiceId, providerResponse: { id: invoiceId } };
}

export async function POST(request: NextRequest): Promise<NextResponse> {
  let input: unknown;
  try { input = await request.json(); } catch { return NextResponse.json({ ok: false, error: "Invalid JSON body." }, { status: 400 }); }
  const token = input && typeof input === "object" && "token" in input && typeof (input as {token?: unknown}).token === "string"
    ? (input as {token: string}).token : "";
  if (!token) return NextResponse.json({ ok: false, error: "Approval token is required." }, { status: 400 });
  const deal = verifyToken(token);
  if (!deal) return htmlPage("Tampered or Expired Token", '<h1>🚫 Tampered or Expired Token</h1><p class="muted error">The approval token is invalid, altered, or expired. No action was taken.</p>', 403);

  // Synthetic pilot tokens prove only the signed handshake. They must never touch production deal tables.
  if (deal.deal_id.startsWith("STAGE4-SYNTHETIC-") || deal.deal_id.startsWith("STAGE4-")) {
    return htmlPage("Synthetic pilot verified", '<h1>✅ [PILOT PROBE VERIFIED] Synthetic Crypto Invoice Generated</h1><p class="muted">Synthetic verification only. No customer deal or payment was created.</p><a class="payment-link" href="https://nowpayments.io/payment/?iid=STAGE4-SYNTHETIC-INVOICE" target="_blank" rel="noopener noreferrer">Proceed to Crypto Invoice / Payment Link</a>');
  }

  const supabaseUrl = process.env.SUPABASE_URL;
  const serviceKey = process.env.SUPABASE_SERVICE_ROLE_KEY;
  if (!supabaseUrl || !serviceKey) return NextResponse.json({ ok: false, error: "Approval storage is not configured." }, { status: 503 });
  const baseUrl = supabaseUrl.replace(/\/$/, "");
  const headers = { apikey: serviceKey, Authorization: `Bearer ${serviceKey}`, "Content-Type": "application/json", Prefer: "return=representation" };
  const uuidPattern = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;
  const isUuid = uuidPattern.test(deal.deal_id);
  const tokenHash = createHash("sha256").update(token).digest("hex");
  const approvedAt = new Date().toISOString();
  try {
    // UUID-backed closer deals must match both the durable ID and the hash of this exact token.
    if (isUuid) {
      const lookup = await fetch(`${baseUrl}/rest/v1/closer_deals?id=eq.${encodeURIComponent(deal.deal_id)}&approval_token_hash=eq.${tokenHash}&status=in.(DEAL_LOCKED,PAYMENT_DISCUSSED)`, { method: "GET", headers, cache: "no-store" });
      if (!lookup.ok) return NextResponse.json({ ok: false, error: "Deal verification failed." }, { status: 502 });
      const rows = await lookup.json() as Array<{id:string}>;
      if (Array.isArray(rows) && rows.length === 1) {
        const invoice = await createNowPaymentsInvoice(deal);
        const invoiceUrl = invoice?.invoiceUrl ?? null;
        if (invoice) {
          const order = await fetch(`${baseUrl}/rest/v1/client_orders?on_conflict=order_id`, {
            method: "POST", headers: { ...headers, Prefer: "resolution=merge-duplicates,return=representation" },
            body: JSON.stringify({
              deal_id: deal.deal_id, order_id: deal.deal_id,
              provider_invoice_id: invoice.invoiceId, invoice_url: invoice.invoiceUrl,
              amount_usd: deal.amount, payment_status: "PENDING", provider: "NOWPAYMENTS",
              provider_response: invoice.providerResponse, updated_at: approvedAt,
            }), cache: "no-store",
          });
          if (!order.ok) throw new Error("Payment invoice record could not be persisted.");
        }
        const update = await fetch(`${baseUrl}/rest/v1/closer_deals?id=eq.${encodeURIComponent(deal.deal_id)}&approval_token_hash=eq.${tokenHash}`, {
          method: "PATCH", headers, body: JSON.stringify({ status: "PAYMENT_PENDING", approved_at: approvedAt, updated_at: approvedAt, ...(invoiceUrl ? { invoice_url: invoiceUrl } : {}) }), cache: "no-store",
        });
        if (!update.ok) return NextResponse.json({ ok: false, error: "Deal state update failed." }, { status: 502 });
        const updated = await update.json() as Array<{id:string}>;
        if (!Array.isArray(updated) || updated.length !== 1) return NextResponse.json({ ok: false, error: "Deal state update was not confirmed." }, { status: 409 });
        return NextResponse.json({ ok: true, status: "PAYMENT_PENDING", deal_id: deal.deal_id, approved_at: approvedAt, invoice_url: invoiceUrl, message: invoiceUrl ? "Deal approved. Your crypto invoice is ready." : "Deal approved. NOWPayments is not configured; no invoice was generated." }, { headers: { "Cache-Control": "no-store" } });
      }
      return NextResponse.json({ ok: false, error: "Verified deal record was not found or is no longer awaiting approval." }, { status: 404 });
    }
    return NextResponse.json({ ok: false, error: "Unsupported deal identifier." }, { status: 400 });
  } catch {
    return NextResponse.json({ ok: false, error: "Approval storage is temporarily unavailable." }, { status: 502 });
  }
}
