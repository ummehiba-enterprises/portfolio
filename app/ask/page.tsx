import type { Metadata } from "next";
import Link from "next/link";
import { AIAssistant } from "../components/AIAssistant";
export const metadata: Metadata = {
  title: "Ask Ummehiba | Software, SaaS & AI Automation Questions",
  description: "Ask Ummehiba Enterprises about custom software, SaaS platforms, AI agents, workflow automation, pricing and project delivery.",
  alternates: { canonical: "/ask" },
  openGraph: { title: "Ask Ummehiba Enterprises", description: "Questions about software engineering, SaaS and AI automation.", url: "/ask", images: ["/blog-og.svg"] },
};
export default function AskPage() {
  return <main className="ask-page"><header className="ask-page-nav"><Link href="/" className="blog-brand">UMMEHIBA<span>.</span></Link><Link href="/blog">Read the articles ↗</Link></header><AIAssistant mode="page"/><footer className="ask-page-footer">Need a detailed estimate? <Link href="/#planner">Explore project scopes</Link> or <Link href="/#contact">send a project brief</Link>.</footer></main>;
}
