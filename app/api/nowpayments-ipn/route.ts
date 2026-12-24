import { createHmac, timingSafeEqual } from "node:crypto";
import { NextRequest, NextResponse } from "next/server";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

function safeEqualHex(expected: string, supplied: string): boolean {
  if (!/^[a-f0-9]{128}$/i.test(supplied)) return false;
  const a=Buffer.from(expected,"hex"), b=Buffer.from(supplied,"hex");
  return a.length===b.length && timingSafeEqual(a,b);
}

export async function POST(request: NextRequest): Promise<NextResponse> {
  const raw=await request.text();
  if(raw.length>64_000) return NextResponse.json({ok:false},{status:413});
  let payload: Record<string,unknown>;
  try { payload=JSON.parse(raw) as Record<string,unknown>; } catch { return NextResponse.json({ok:false},{status:400}); }
  const secret=process.env.NOWPAYMENTS_IPN_SECRET || "";
  const signature=request.headers.get("x-nowpayments-sig") || "";
  if(secret.length<24) return NextResponse.json({ok:false,error:"IPN secret unavailable"},{status:503});
  const canonical=(value:unknown):unknown => Array.isArray(value)?value.map(canonical):value && typeof value==="object"?Object.fromEntries(Object.entries(value as Record<string,unknown>).sort(([a],[b])=>a.localeCompare(b)).map(([k,v])=>[k,canonical(v)])):value;
  const signed=createHmac("sha512",secret).update(JSON.stringify(canonical(payload))).digest("hex");
  if(!safeEqualHex(signed,signature)) return NextResponse.json({ok:false,error:"Invalid IPN signature"},{status:401});
  const paymentId=String(payload.payment_id || "");
  const invoiceId=String(payload.invoice_id || "");
  const orderId=String(payload.order_id || "");
  const status=String(payload.payment_status || "").toLowerCase();
  if(!paymentId || !invoiceId || !orderId || status!=="finished") return NextResponse.json({ok:true,ignored:true});
  const priceCurrency=String(payload.price_currency || "").toLowerCase();
  const priceAmount=Number(payload.price_amount);
  if(priceCurrency!=="usd" || !Number.isFinite(priceAmount) || priceAmount<=0) return NextResponse.json({ok:false,error:"Invalid invoice amount/currency"},{status:400});
  const base=(process.env.SUPABASE_URL || "").replace(/\/$/,"");
  const key=process.env.SUPABASE_SERVICE_ROLE_KEY || "";
  if(!base || !key) return NextResponse.json({ok:false,error:"Payment database unavailable"},{status:503});
  const headers={apikey:key,Authorization:`Bearer ${key}`,"Content-Type":"application/json",Prefer:"return=representation"};
  try {
    const lookup=await fetch(`${base}/rest/v1/client_orders?select=order_id,provider_invoice_id,provider_payment_id,amount_usd,payment_status,txid&order_id=eq.${encodeURIComponent(orderId)}&provider_invoice_id=eq.${encodeURIComponent(invoiceId)}&limit=1`,{headers,cache:"no-store"});
    if(!lookup.ok) throw new Error("payment lookup failed");
    const rows=await lookup.json() as Array<{order_id:string;provider_invoice_id:string;provider_payment_id:string|null;amount_usd:number;payment_status:string;txid:string|null}>;
    if(rows.length!==1) return NextResponse.json({ok:false,error:"No matching invoice"},{status:404});
    const order=rows[0];
    if(Math.abs(Number(order.amount_usd)-priceAmount)>0.01) return NextResponse.json({ok:false,error:"Invoice amount mismatch"},{status:409});
    if(order.provider_payment_id && order.provider_payment_id!==paymentId) return NextResponse.json({ok:false,error:"Payment ID does not match this invoice"},{status:409});
    if(order.payment_status==="PAID_CONFIRMED") return NextResponse.json({ok:true,duplicate:true,status:"PAID_CONFIRMED"});
    const txid=String(payload.payin_hash || payload.txid || "");
    if(!txid) return NextResponse.json({ok:false,error:"Missing blockchain transaction reference"},{status:400});
    const paymentPredicate=order.provider_payment_id
      ? `provider_payment_id=eq.${encodeURIComponent(order.provider_payment_id)}`
      : "provider_payment_id=is.null";
    const update=await fetch(`${base}/rest/v1/client_orders?order_id=eq.${encodeURIComponent(orderId)}&provider_invoice_id=eq.${encodeURIComponent(invoiceId)}&payment_status=eq.PENDING&${paymentPredicate}`,{method:"PATCH",headers,body:JSON.stringify({provider_payment_id:paymentId,payment_status:"PAID_CONFIRMED",txid,payment_verified_at:new Date().toISOString(),provider_response:{payment_id:paymentId,invoice_id:invoiceId}}),cache:"no-store"});
    if(!update.ok) throw new Error("payment confirmation update failed");
    const updated=await update.json() as Array<{order_id:string;amount_usd:number}>;
    if(updated.length!==1) return NextResponse.json({ok:true,duplicate:true,status:"PAID_CONFIRMED"});
    const webhook=process.env.DISCORD_BOSS_WEBHOOK_URL || "";
    if(webhook) {
      const alert={content:"@everyone",allowed_mentions:{parse:["everyone"]},embeds:[{title:"RED — VERIFIED PAYMENT CONFIRMED",color:15158332,fields:[{name:"Order",value:orderId},{name:"Payment ID",value:paymentId},{name:"Blockchain TxID",value:txid.slice(0,180)},{name:"Confirmed amount (USD)",value:`$${priceAmount.toFixed(2)}`},{name:"Database state",value:"PAID_CONFIRMED"}]}]};
      const sent=await fetch(webhook,{method:"POST",headers:{"Content-Type":"application/json","User-Agent":"UmmeHiba-Agency-Bot/1.0"},body:JSON.stringify(alert),cache:"no-store"});
      if(!sent.ok) console.error("Verified payment alert delivery failed",sent.status);
    }
    return NextResponse.json({ok:true,status:"PAID_CONFIRMED",order_id:orderId},{headers:{"Cache-Control":"no-store"}});
  } catch {
    return NextResponse.json({ok:false,error:"Payment event could not be persisted"},{status:502});
  }
}
