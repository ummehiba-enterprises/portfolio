import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";
import { articles, formatArticleDate, getArticle } from "../../../lib/blog";
import { BlogContent } from "../../components/BlogContent";

const site = "https://ummehiba-agency-hq.vercel.app";
export const dynamicParams = false;
export function generateStaticParams() { return articles.map((article) => ({ slug: article.slug })); }
export async function generateMetadata({ params }: { params: Promise<{ slug: string }> }): Promise<Metadata> {
  const { slug } = await params;
  const article = getArticle(slug);
  if (!article) return {};
  const canonical = `/blog/${article.slug}`;
  return {
    title: article.title,
    description: article.description,
    keywords: article.tags,
    alternates: { canonical },
    openGraph: { type: "article", title: article.title, description: article.description, url: canonical, publishedTime: new Date(article.date + "T12:00:00Z").toISOString(), images: [{ url: "/blog-og.svg", width: 1200, height: 630, alt: article.title }] },
    twitter: { card: "summary_large_image", title: article.title, description: article.description, images: ["/blog-og.svg"] },
  };
}
export default async function ArticlePage({ params }: { params: Promise<{ slug: string }> }) {
  const { slug } = await params;
  const article = getArticle(slug);
  if (!article) notFound();
  const canonical = `${site}/blog/${article.slug}`;
  const schema = { "@context": "https://schema.org", "@type": "Article", headline: article.title, description: article.description, datePublished: new Date(article.date + "T12:00:00Z").toISOString(), dateModified: new Date(article.date + "T12:00:00Z").toISOString(), author: { "@type": "Organization", name: "Ummehiba Enterprises" }, publisher: { "@type": "Organization", name: "Ummehiba Enterprises", logo: { "@type": "ImageObject", url: `${site}/favicon.svg` } }, mainEntityOfPage: canonical, image: `${site}/blog-og.svg`, keywords: article.tags.join(", ") };
  const related = articles.filter((item) => item.slug !== article.slug).slice(0, 2);
  return <article className="article-page">
    <script type="application/ld+json" dangerouslySetInnerHTML={{ __html: JSON.stringify(schema).replace(/</g, "\\u003c") }}/>
    <div className="article-breadcrumb"><Link href="/blog">← All articles</Link><span>/</span><span>{article.category}</span></div>
    <header className="article-header"><span className="blog-eyebrow">{article.category.toUpperCase()} / INSIGHT</span><h1>{article.title}</h1><p>{article.excerpt}</p><div className="blog-meta"><span>{formatArticleDate(article.date)}</span><span>{article.readTime}</span></div></header>
    <div className="article-cover" role="img" aria-label={`Editorial cover for ${article.title}`}><span>UMMEHIBA / INSIGHTS</span><strong>{article.category.toUpperCase()}</strong><i>BUILD WITH CLARITY.</i></div>
    <BlogContent markdown={article.body}/>
    <div className="article-cta"><span className="blog-eyebrow">NEXT STEP</span><h2>Have a related project in mind?</h2><p>Share the problem, the systems involved and what a useful outcome would look like.</p><div><Link href="/#planner" className="blog-action">Review project scopes ↗</Link><Link href="/#contact" className="blog-action secondary">Send a project brief ↗</Link></div></div>
    <section className="related-articles"><span className="blog-eyebrow">KEEP READING</span><h2>Related articles</h2><div>{related.map((item) => <Link key={item.slug} href={`/blog/${item.slug}`}><span>{item.category} · {item.readTime}</span><strong>{item.title}</strong><em>Read article ↗</em></Link>)}</div></section>
  </article>;
}
