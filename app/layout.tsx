import type { ReactNode } from "react";
import "./globals.css";
import { AIAssistant } from "./components/AIAssistant";
export const metadata={title:"Ummehiba Enterprises | Software Engineering & AI Automation",description:"Custom software, SaaS platforms and AI-powered operations.",metadataBase:new URL("https://ummehiba-agency-hq.vercel.app"),robots:{index:true,follow:true}};
export default function RootLayout({children}:{children:ReactNode}){return <html lang="en"><head><meta name="google-site-verification" content="RmwSZrV1rgQ54LgvkHaDMoHDAFhiRV8OGr71sWPkEYo" /></head><body>{children}<AIAssistant mode="floating"/></body></html>}
