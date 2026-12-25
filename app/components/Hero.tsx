"use client";
import {useEffect,useRef} from "react";

type Particle={x:number;y:number;vx:number;vy:number;r:number};
export function Hero(){
 const canvasRef=useRef<HTMLCanvasElement>(null);
 useEffect(()=>{
  const canvas=canvasRef.current;if(!canvas)return;
  const ctx=canvas.getContext("2d");if(!ctx)return;
  const reduce=window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  let width=0,height=0,frame=0,raf=0;
  let particles:Particle[]=[];
  const resize=()=>{
   const rect=canvas.getBoundingClientRect();width=rect.width;height=rect.height;
   const dpr=Math.min(window.devicePixelRatio||1,1.5);
   canvas.width=Math.round(width*dpr);canvas.height=Math.round(height*dpr);
   ctx.setTransform(dpr,0,0,dpr,0,0);
   const count=Math.max(50,Math.min(72,Math.round(width/17)));
   particles=Array.from({length:count},()=>({x:Math.random()*width,y:Math.random()*height,vx:(Math.random()-.5)*.22,vy:(Math.random()-.5)*.22,r:.7+Math.random()*1.35}));
  };
  const draw=()=>{
   ctx.clearRect(0,0,width,height);
   for(let i=0;i<particles.length;i++){
    const p=particles[i];
    if(!reduce){p.x+=p.vx;p.y+=p.vy;if(p.x<0||p.x>width)p.vx*=-1;if(p.y<0||p.y>height)p.vy*=-1;}
    for(let j=i+1;j<particles.length;j++){
     const q=particles[j],dx=p.x-q.x,dy=p.y-q.y,d=Math.hypot(dx,dy);
     if(d<132){ctx.strokeStyle=`rgba(112,164,255,${(1-d/132)*.17})`;ctx.lineWidth=.65;ctx.beginPath();ctx.moveTo(p.x,p.y);ctx.lineTo(q.x,q.y);ctx.stroke();}
    }
    ctx.beginPath();ctx.arc(p.x,p.y,p.r,0,Math.PI*2);ctx.fillStyle="rgba(207,226,255,.72)";ctx.shadowBlur=9;ctx.shadowColor="#6da6ff";ctx.fill();ctx.shadowBlur=0;
   }
   if(!reduce)raf=requestAnimationFrame(draw);
  };
  resize();draw();
  const observer=new ResizeObserver(resize);observer.observe(canvas);
  return()=>{cancelAnimationFrame(raf);observer.disconnect();};
 },[]);
 return <section className="lux-hero" id="top">
  <canvas ref={canvasRef} className="hero-canvas" aria-hidden="true"/>
  <div className="hero-wash"/>
  <div className="shell hero-inner">
   <div className="hero-kicker"><span/> INDEPENDENT SOFTWARE & AI ENGINEERING</div>
   <h1>Engineering the<br/><span>next advantage.</span></h1>
   <p className="hero-copy">We design and build the digital systems ambitious businesses need to move with clarity, precision and confidence.</p>
   <div className="hero-actions"><a className="lux-btn" href="#planner">Discuss a project <span>↗</span></a><a className="text-link" href="#capabilities">Explore our capabilities <span>↓</span></a></div>
   <div className="hero-foot"><span>STRATEGY · ENGINEERING · OPERATIONS</span><span>BUILT FOR WHAT'S NEXT</span></div>
  </div>
 </section>;
}
