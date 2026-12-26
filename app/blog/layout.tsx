import type { ReactNode } from "react";
import Link from "next/link";

export default function BlogLayout({ children }: { children: ReactNode }) {
  return <div className="blog-root">
    <header className="blog-top"><div className="blog-top-inner"><Link href="/" className="blog-brand">UMMEHIBA<span>.</span></Link><nav aria-label="Main navigation"><Link href="/blog">Articles</Link><Link href="/#planner">Project planner</Link><Link href="/#contact" className="blog-top-cta">Discuss a project ↗</Link></nav></div></header>
    <div className="blog-layout"><main className="blog-main">{children}</main><aside className="blog-sidebar"><div className="sidebar-sticky"><span className="blog-eyebrow">UMMEHIBA / INSIGHTS</span><h2>Ideas for building better systems.</h2><p>Practical notes on software engineering, AI and business operations. Clear trade-offs, no hype.</p><div className="sidebar-links"><Link href="/ask">Ask a question ↗</Link><Link href="/#planner">Explore project scopes ↗</Link><Link href="/#contact">Talk to our team ↗</Link></div><div className="sidebar-note">London, UK · Remote global delivery</div></div></aside></div>
    <footer className="blog-footer"><div><Link href="/" className="blog-brand">UMMEHIBA<span>.</span></Link><span>Software engineering & AI automation</span></div><div><Link href="/privacy">Privacy</Link><Link href="/terms">Terms</Link><Link href="/ask">Ask us</Link></div></footer>
  </div>;
}
