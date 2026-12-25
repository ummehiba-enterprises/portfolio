import type { Metadata } from "next";
import { BlogListing } from "../components/BlogListing";

export const metadata: Metadata = {
  title: "Latest Articles on AI, SaaS & Web Development | Ummehiba",
  description: "Practical articles on custom website costs, AI agents, client portals, SaaS MVPs and workflow automation from Ummehiba Enterprises.",
  alternates: { canonical: "/blog" },
  openGraph: { title: "Latest Articles | Ummehiba Enterprises", description: "Practical notes on software engineering, AI and business operations.", url: "/blog", type: "website", images: [{ url: "/blog-og.svg", width: 1200, height: 630, alt: "Ummehiba Enterprises insights" }] },
};
export default function BlogPage() {
  return <><div className="blog-heading"><span className="blog-eyebrow">FIELD NOTES / ENGINEERING & OPERATIONS</span><h1>Latest Articles</h1><p>Clear explanations for decisions about software, SaaS products and automation.</p></div><BlogListing/></>;
}
