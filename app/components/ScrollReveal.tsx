"use client";
import {useEffect,useRef,useState,type ReactNode} from "react";
export function ScrollReveal({children,className=""}:{children:ReactNode;className?:string}){
 const ref=useRef<HTMLDivElement>(null);const [visible,setVisible]=useState(false);
 useEffect(()=>{const node=ref.current;if(!node)return;
  if(!("IntersectionObserver" in window)){setVisible(true);return;}
  const observer=new IntersectionObserver(([entry])=>{if(entry.isIntersecting){setVisible(true);observer.disconnect();}},{threshold:.12,rootMargin:"0px 0px -36px 0px"});
  observer.observe(node);return()=>observer.disconnect();
 },[]);
 return <div ref={ref} className={`scroll-reveal ${visible?"is-visible":""} ${className}`}>{children}</div>;
}
