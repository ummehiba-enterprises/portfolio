import { createHmac, createHash, timingSafeEqual } from "node:crypto";
import { NextRequest, NextResponse } from "next/server";
export const runtime="nodejs";
export const dynamic="force-dynamic";
function verify(raw:string,h:Headers,secret:string):boolean{
 const id=h.get("svix-id")||"",ts=h.get("svix-timestamp")||"",sig=h.get("svix-signature")||"";
 if(!id||!/^\d+$/.test(ts)||Math.abs(Date.now()/1000-Number(ts))>300||!secret.startsWith("whsec_"))return false;
 const key=Buffer.from(secret.slice(6),"base64"),expected=createHmac("sha256",key).update(`${id}.${ts}.${raw}`).digest();
 return sig.split(" ").some(v=>{const [ver,b64]=v.split(",");if(ver!=="v1"||!b64)return false;const actual=Buffer.from(b64,"base64");return actual.length===expected.length&&timingSafeEqual(actual,expected);});
}
export async function POST(req:NextRequest):Promise<NextResponse>{
 const raw=await req.text();if(raw.length>128000)return NextResponse.json({ok:false},{status:413});
 if(!verify(raw,req.headers,process.env.RESEND_WEBHOOK_SECRET||""))return NextResponse.json({ok:false,error:"Invalid signature"},{status:401});
 let event:Record<string,unknown>;try{event=JSON.parse(raw) as Record<string,unknown>;}catch{return NextResponse.json({ok:false},{status:400});}
 const id=req.headers.get("svix-id")||String(event.id||""),type=String(event.type||"");
 const data=(event.data&&typeof event.data==="object"?event.data:{}) as Record<string,unknown>;
 const messageId=String(data.email_id||data.id||"");
 if(!id||!messageId)return NextResponse.json({ok:true,ignored:true});
 const status=type==="email.delivered"?"DELIVERED":type==="email.bounced"?"HARD_BOUNCED":type==="email.complained"?"COMPLAINED":null;
 if(!status)return NextResponse.json({ok:true,ignored:true});
 const recipients=(Array.isArray(data.to)?data.to:[]) as string[];
 const email=String(recipients[0]||data.email||"").trim().toLowerCase();
 const base=(process.env.SUPABASE_URL||"").replace(/\/$/,""),key=process.env.SUPABASE_SERVICE_ROLE_KEY||"";
 if(!base||!key)return NextResponse.json({ok:false},{status:503});
 const headers={apikey:key,Authorization:`Bearer ${key}`,"Content-Type":"application/json",Prefer:"return=representation,resolution=ignore-duplicates"};
 try{
  const digest=email?createHash("sha256").update(email).digest("hex"):null;
  const claim=await fetch(`${base}/rest/v1/outbound_provider_events`,{method:"POST",headers,body:JSON.stringify({provider_event_id:id,provider_message_id:messageId,event_type:type,recipient_hash:digest}),cache:"no-store"});
  if(claim.status===409)return NextResponse.json({ok:true,duplicate:true});
  if(!claim.ok)throw new Error("provider event idempotency write failed");
  const claimed=await claim.json() as unknown[];
  if(!Array.isArray(claimed)||claimed.length===0)return NextResponse.json({ok:true,duplicate:true});
  const update=await fetch(`${base}/rest/v1/outbound_delivery_ledger?provider_message_id=eq.${encodeURIComponent(messageId)}&status=in.(SENT,DELIVERED)`,{method:"PATCH",headers,body:JSON.stringify({status,updated_at:new Date().toISOString()}),cache:"no-store"});
  if(!update.ok)throw new Error("delivery ledger update failed");
  if((status==="HARD_BOUNCED"||status==="COMPLAINED")&&email){
   const suppressed=await fetch(`${base}/rest/v1/suppression_list`,{method:"POST",headers,body:JSON.stringify({canonical_email:email,email_hash:digest,reason:status,source:"resend_provider_webhook"}),cache:"no-store"});
   if(!suppressed.ok)throw new Error("suppression write failed");
  }
  const bossWebhook=process.env.DISCORD_BOSS_WEBHOOK_URL||process.env.DISCORD_BOSS_WEBHOOK||"";
  if(bossWebhook){
   try{
    await fetch(bossWebhook,{method:"POST",headers:{"Content-Type":"application/json","User-Agent":"UmmeHiba-Resend-Delivery-Reporter/1.0"},body:JSON.stringify({
     content:"",
     embeds:[{title:"Resend delivery update",color:status==="DELIVERED"?3066993:15158332,fields:[
      {name:"Delivery status",value:status,inline:true},
      {name:"Recipient",value:email||"Not supplied",inline:true},
      {name:"Resend message ID",value:messageId,inline:false},
     ]}],
    }),cache:"no-store"});
   }catch{/* Discord reporting must not block verified provider-event persistence. */}
  }
  return NextResponse.json({ok:true,status});
 }catch{return NextResponse.json({ok:false,error:"Provider event could not be persisted"},{status:502});}
}
