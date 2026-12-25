import type { ReactNode } from "react";
import "./globals.css";
export const metadata={title:"Ummehiba Enterprises | Software Engineering & AI Automation",description:"Custom software, SaaS platforms and AI-powered operations.",metadataBase:new URL("https://ummehiba-agency-hq.vercel.app"),robots:{index:true,follow:true}};
export default function RootLayout({children}:{children:ReactNode}){return <html lang="en" data-theme="dark"><body>{children}</body></html>}
