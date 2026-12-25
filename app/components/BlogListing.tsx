"use client";
import { useMemo, useState } from "react";
import Link from "next/link";
import { articles, categories, formatArticleDate } from "../../lib/blog";

export function BlogListing() {
  const [active, setActive] = useState<(typeof categories)[number]>("All");
  const filtered = useMemo(() => active === "All" ? articles : articles.filter((article) => article.category === active), [active]);
  return <div className="blog-listing">
    <div className="blog-filters" role="group" aria-label="Filter articles by category">
      {categories.map((category) => <button type="button" key={category} className={active === category ? "active" : ""} aria-pressed={active === category} onClick={() => setActive(category)}>{category}</button>)}
    </div>
    <div className="blog-grid">
      {filtered.map((article, index) => <article className="blog-card" key={article.slug}>
        <Link href={`/blog/${article.slug}`} className="blog-card-link">
          <div className={`blog-thumb thumb-${index % 5}`} role="img" aria-label={`${article.category} article: ${article.title}`}>
            <span className="thumb-index">0{articles.indexOf(article) + 1}</span><span className="thumb-word">{article.category.toUpperCase()}</span><span className="thumb-line"/>
          </div>
          <div className="blog-card-body"><div className="blog-meta"><span>{article.category}</span><span>{formatArticleDate(article.date)}</span><span>{article.readTime}</span></div>
            <h2>{article.title}</h2><p>{article.excerpt}</p><span className="blog-read">Read article <span aria-hidden="true">↗</span></span>
          </div>
        </Link>
      </article>)}
    </div>
    {filtered.length === 0 && <p className="blog-empty">No articles in this category yet.</p>}
  </div>;
}
