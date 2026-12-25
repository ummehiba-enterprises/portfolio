import { createHash } from "node:crypto";
import { resolveMx } from "node:dns/promises";
import { NextRequest, NextResponse } from "next/server";
export const runtime="nodejs";
export const dynamic="force-dynamic";
const json=(body:unknown,status=200)=>NextResponse.json(body,{status,headers:{"Cache-Control":"no-store"}});
type Scope={name:string;low:number;high:number|null};
const SCOPES:Scope[]=[
{name:"Custom Web Platform MVP",low:1000,high:1500},
{name:"Full-Stack SaaS Platform",low:2000,high:3500},
{name:"Autonomous AI Agent Suite",low:1800,high:3000},
{name:"Enterprise Workflow Automation",low:2500,high:4500},
{name:"Multi-Agent Autonomous Operations",low:4000,high:7000},
{name:"Custom Enterprise Architecture",low:5000,high:null},
];
type Inquiry={name:string;email:string;company:string;brief:string;tier:string;estimate:string;sprint:string};
function clean(value:unknown,max:number):string{return typeof value==="string"?value.trim().slice(0,max):"";}
const ACK={ok:true,message:"Thank you. We’ll be in touch shortly."};
export async function POST(request:NextRequest){
 let input:Record<string,unknown>;
 try{const body:unknown=await request.json();if(!body||typeof body!=="object"||Array.isArray(body))return json({error:"Please check your submission."},400);input=body as Record<string,unknown>;}
 catch{return json({error:"Please check your submission."},400);}
 if(clean(input.honeypot,200))return json(ACK,200);
 const requestedTier=clean(input.project_tier,80),scope=SCOPES.find(item=>item.name===requestedTier),sprint=input.sprint==="accelerated"?"accelerated":"standard";
 if(!scope)return json({error:"Please select a published project scope."},400);
 const multiplier=sprint==="accelerated"?1.25:1,money=(value:number)=>"$"+Math.round(value*multiplier).toLocaleString("en-US");
 const estimate=scope.high===null?money(scope.low)+"+":money(scope.low)+" – "+money(scope.high);
 const inquiry:Inquiry={name:clean(input.name,100),email:clean(input.email,254).toLowerCase(),company:clean(input.company,120),brief:clean(input.brief,3000),tier:requestedTier,estimate,sprint:sprint==="accelerated"?"Accelerated · 1.25×":"Standard · 1.0×"};
 if(inquiry.name.length<2||!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(inquiry.email)||!inquiry.company||inquiry.brief.length<20)return json({error:"Please check your name, work email, company and project brief."},400);
 const supabaseUrl=process.env.SUPABASE_URL,serviceKey=process.env.SUPABASE_SERVICE_ROLE_KEY;
 if(!supabaseUrl||!serviceKey){console.error("Inquiry persistence is not configured.");return json({error:"We couldn’t submit your inquiry just now. Please try again shortly."},503);}
 try{const mx=await resolveMx(inquiry.email.split("@")[1]);if(!mx.length)return json({error:"Please use a valid business email address."},422);}
 catch{return json({error:"Please use a valid business email address."},422);}
 const forwarded=request.headers.get("x-vercel-forwarded-for")||request.headers.get("x-real-ip")||request.headers.get("x-forwarded-for")?.split(",")[0]?.trim()||"unknown";
 const contactHash=createHash("sha256").update((process.env.RATE_LIMIT_SALT||serviceKey)+":"+forwarded).digest("hex");
 const base=supabaseUrl.replace(/\/$/,""),headers={apikey:serviceKey,Authorization:`Bearer ${serviceKey}`,"Content-Type":"application/json"};
 try{
  const limit=await fetch(`${base}/rest/v1/rpc/consume_public_contact_rate_limit`,{method:"POST",headers,body:JSON.stringify({p_contact_hash:contactHash,p_limit:5,p_window_seconds:3600}),cache:"no-store"});
  if(!limit.ok){console.error("Inquiry rate-limit RPC unavailable:",limit.status);return json(ACK,200);}
  const allowed:unknown=await limit.json();
  if(allowed!==true){console.warn("Public inquiry rate limit reached:",contactHash.slice(0,12));return json(ACK,200);}
 }catch{console.error("Inquiry rate-limit check failed.");return json(ACK,200);}
 const saved=await fetch(`${base}/rest/v1/portfolio_inquiries`,{method:"POST",headers:{...headers,Prefer:"return=representation"},body:JSON.stringify({business_name:inquiry.company,client_email:inquiry.email,project_tier:inquiry.tier,project_brief:inquiry.brief,status:"NEW_LEAD"}),cache:"no-store"});
 if(!saved.ok){console.error("Inquiry insert failed:",saved.status);return json({error:"We couldn’t submit your inquiry just now. Please try again shortly."},502);}
 let rows:Array<{id?:string}>=[];
 try{rows=await saved.json();}catch{/* keep a minimal recorded reference */}
 const leadId=rows[0]?.id||"recorded",webhook=process.env.DISCORD_DEAL_WEBHOOK_URL;
 if(webhook){const embed={title:"New Ummehiba agency inquiry",color:3447003,fields:[
 {name:"Name",value:inquiry.name.slice(0,200),inline:true},{name:"Company",value:inquiry.company.slice(0,200),inline:true},{name:"Work email",value:inquiry.email.slice(0,200),inline:true},{name:"Scope",value:inquiry.tier.slice(0,200)},{name:"Indicative estimate",value:inquiry.estimate},{name:"Sprint",value:inquiry.sprint},{name:"Project brief",value:inquiry.brief.slice(0,900)||"Not provided"}],footer:{text:`Lead reference: ${leadId}`},timestamp:new Date().toISOString()};
 try{const alert=await fetch(webhook,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({embeds:[embed]}),cache:"no-store"});if(!alert.ok)console.error("Discord inquiry alert failed:",alert.status);}catch{console.error("Discord inquiry alert request failed.");}}
 return json({ok:true,id:leadId,message:ACK.message},200);
}
