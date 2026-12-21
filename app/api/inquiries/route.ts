import {createHash} from "node:crypto";
import {resolveMx} from "node:dns/promises";
import {NextRequest,NextResponse} from "next/server";
export const runtime="nodejs"; export const dynamic="force-dynamic";
const reply=(data:unknown,status=200)=>NextResponse.json(data,{status,headers:{"Cache-Control":"no-store"}});
export async function POST(req:NextRequest){
 let x:any;try{x=await req.json()}catch{return reply({error:"Invalid request body."},400)}
 if(String(x.honeypot||"").trim())return reply({ok:true});
 const name=String(x.name||"").trim(),email=String(x.email||"").trim().toLowerCase(),company=String(x.company||"").trim(),brief=String(x.brief||"").trim(),tier=String(x.project_tier||"").trim();
 if(name.length<2||name.length>100||email.length>254||! /^[^\\s@]+@[^\\s@]+\\.[^\\s@]+$/.test(email)||!company||company.length>120||brief.length<20||brief.length>3000||tier.length<2||tier.length>80)return reply({error:"Please check your name, work email, company and project brief."},400);
 const supa=process.env.SUPABASE_URL,key=process.env.SUPABASE_SERVICE_ROLE_KEY;if(!supa||!key)return reply({error:"Inquiry service is temporarily unavailable."},503);
 try{const mx=await resolveMx(email.split("@")[1]);if(!mx.length)return reply({error:"Email domain has no mail exchanger. Use a valid business email."},422)}catch{return reply({error:"Could not verify email domain mail routing."},422)}
 const ip=req.headers.get("x-real-ip")||req.headers.get("x-forwarded-for")?.split(",")[0]?.trim()||"unknown",salt=process.env.RATE_LIMIT_SALT||key,hash=createHash("sha256").update(salt+":"+ip).digest("hex"),base=supa.replace(/\\/$/,""),headers={apikey:key,Authorization:"Bearer "+key,"Content-Type":"application/json"};
 // Use the existing public_contact_rate_limits schema; fail closed if RPC is unavailable.
 try{const r=await fetch(base+"/rest/v1/rpc/consume_public_contact_rate_limit",{method:"POST",headers,body:JSON.stringify({p_contact_hash:hash,p_limit:5,p_window_seconds:3600}),cache:"no-store"});if(!r.ok)return reply({error:"Inquiry protection is not configured. Please try later."},503);const result=await r.json();if(result===false||result?.allowed===false)return reply({error:"Too many requests. Please try again later."},429)}catch{return reply({error:"Inquiry protection is unavailable."},503)}
 const saved=await fetch(base+"/rest/v1/portfolio_inquiries",{method:"POST",headers:{...headers,Prefer:"return=representation"},body:JSON.stringify({business_name:company,client_email:email,project_tier:tier,project_brief:brief,status:"NEW_LEAD"}),cache:"no-store"});
 if(!saved.ok)return reply({error:"Could not save inquiry. Please try later."},502);
 const rows=await saved.json(),id=rows?.[0]?.id||"recorded",hook=process.env.DISCORD_DEAL_WEBHOOK_URL;
 if(hook){try{const sent=await fetch(hook,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({embeds:[{title:"New website project inquiry",color:3447003,fields:[{name:"Name",value:name.slice(0,200),inline:true},{name:"Company",value:company.slice(0,200),inline:true},{name:"Email",value:email.slice(0,200),inline:true},{name:"Scope",value:tier.slice(0,80)},{name:"Estimate",value:String(x.estimate_usd||"To be scoped").slice(0,100)},{name:"Brief",value:brief.slice(0,900)}],footer:{text:"Lead ID: "+id}}]})});if(!sent.ok)console.error("Discord inquiry webhook returned",sent.status)}catch{console.error("Discord inquiry webhook failed")}}
 return reply({ok:true,id},201);
}