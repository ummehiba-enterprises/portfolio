import { NextResponse } from "next/server";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

// Readiness only: never calls NOWPayments or creates an invoice.
export async function GET() {
  const paymentReady = Boolean(
    process.env.NOWPAYMENTS_API_KEY &&
    process.env.NOWPAYMENTS_IPN_SECRET &&
    process.env.SUPABASE_URL &&
    process.env.SUPABASE_SERVICE_ROLE_KEY
  );

  return NextResponse.json(
    { ok: true, payment_ready: paymentReady },
    { status: 200, headers: { "Cache-Control": "no-store" } }
  );
}
