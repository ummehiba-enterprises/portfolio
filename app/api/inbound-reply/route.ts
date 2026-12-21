import { createHmac, createHash, timingSafeEqual } from "node:crypto";
import { NextRequest, NextResponse } from "next/server";

export const runtime="nodejs";
export const dynamic="force-dynamic";

function verifySvix(raw:string,headers:Headers,secret:string):boolean {
  const id=headers.get("svix-id")||"", timestamp=headers.get("svix-timestamp")||"", signature=headers.get("svix-signature")||"";
  if(!id || !/^\d+$/.test(timestamp) || !signature || !secret.startsWith("whsec_")) return false;
  if(Math.abs(Date.now()/1000-Number(timestamp))>300) return false;
  let key:Buffer;
  try { key=Buffer.from(secret.slice(6),"base64"); } catch { return false; }
  const expected=createHmac("sha256",key).update(`${id}.${timestamp}.${raw}`).digest();
  return signature.split(" ").some(part=>{const [version,value]=part.split(",");if(version!=="v1"||!value)return false;try{const actual=Buffer.from(value,"base64");return actual.length===expected.length&&timingSafeEqual(actual,expected);}catch{return false;}});
}
function classify(text:string):"INTERESTED"|"TECHNICAL_OBJECTION"|"PRICING_NEGOTIATION"|"OPT_OUT" {
  if(/\b(stop|unsubscribe|remove me|do not contact|don't contact|opt.?out)\b/i.test(text)) return "OPT_OUT";
  if(/\b(price|pricing|budget|discount|cheaper|cost|quote|afford)\b/i.test(text)) return "PRICING_NEGOTIATION";
  if(/\b(api|integration|security|technical|architecture|stack|latency|deployment|feature|how would)\b/i.test(text)) return "TECHNICAL_OBJECTION";
  return "INTERESTED";
}
export async function POST(request:NextRequest):Promise<NextResponse> {
  const raw=await request.text(); if(raw.length>256_000)return NextResponse.json({ok:false},{status:413});
  if(!verifySvix(raw,request.headers,process.env.RESEND_WEBHOOK_SECRET||""))return NextResponse.json({ok:false,error:"Invalid webhook signature"},{status:401});
  let event:Record<string,unknown>;try{event=JSON.parse(raw) as Record<string,unknown>;}catch{return NextResponse.json({ok:false},{status:400});}
  const id=request.headers.get("svix-id")||String(event.id||"");
  const data=(event.data&&typeof event.data==="object"?event.data:{}) as Record<string,unknown>;
  const type=String(event.type||"");
  if(type!=="email.received")return NextResponse.json({ok:true,ignored:true});
  let email=String(data.from||"").match(/<([^>]+)>/)?.[1]||String(data.from||"");
  email=email.trim().toLowerCase();
  let body=String(data.text||data.text_body||"");
  if(!body && data.email_id && process.env.RESEND_API_KEY){
    try{const fetched=await fetch(`https://api.resend.com/emails/receiving/${encodeURIComponent(String(data.email_id))}`,{headers:{Authorization:`Bearer ${process.env.RESEND_API_KEY}`},cache:"no-store"});if(fetched.ok){const msg=await fetched.json() as Record<string,unknown>;body=String(msg.text||msg.text_body||msg.html||"");if(!email)email=String(msg.from||"").toLowerCase();}}catch{return NextResponse.json({ok:false,error:"Could not retrieve inbound message"},{status:502});}
  }
  if(!id || !email.includes("@") || !body)return NextResponse.json({ok:false,error:"Inbound event missing sender or message content"},{status:400});
  const base=(process.env.SUPABASE_URL||"").replace(/\/$/,""),key=process.env.SUPABASE_SERVICE_ROLE_KEY||"";
  if(!base||!key)return NextResponse.json({ok:false,error:"Reply storage unavailable"},{status:503});
  const headers={apikey:key,Authorization:`Bearer ${key}`,"Content-Type":"application/json",Prefer:"return=minimal,resolution=ignore-duplicates"};
  const intent=classify(body), hash=createHash("sha256").update(body).digest("hex");
  try{
    const eventWrite=await fetch(`${base}/rest/v1/closer_reply_events`,{method:"POST",headers,body:JSON.stringify({provider_event_id:id,client_email:email,intent,message_hash:hash,outcome:intent==="OPT_OUT"?"SUPPRESSED":"ROUTED_TO_CLOSER"}),cache:"no-store"});
    if(!eventWrite.ok)throw new Error("event write failed");
    if(intent==="OPT_OUT"){
      const canonical=email.trim().toLowerCase(),digest=createHash("sha256").update(canonical).digest("hex");
      const suppressed=await fetch(`${base}/rest/v1/suppression_list`,{method:"POST",headers,body:JSON.stringify({canonical_email:canonical,email_hash:digest,reason:"Inbound STOP / unsubscribe request",source:"resend_inbound_reply"}),cache:"no-store"});
      if(!suppressed.ok)throw new Error("suppression write failed");
    }
    return NextResponse.json({ok:true,intent,outcome:intent==="OPT_OUT"?"SUPPRESSED":"QUEUED_FOR_CLOSER"},{headers:{"Cache-Control":"no-store"}});
  }catch{return NextResponse.json({ok:false,error:"Inbound reply could not be durably recorded"},{status:502});}
}
