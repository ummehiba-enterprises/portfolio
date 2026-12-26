import type { MetadataRoute } from "next";
import { articles } from "../lib/blog";
export default function sitemap(): MetadataRoute.Sitemap {
  const base = "https://ummehiba-agency-hq.vercel.app";
  const fixed = ["", "/blog", "/ask", "/privacy", "/terms", "/security", "/compliance"].map((path) => ({ url: base + path, lastModified: new Date("2026-12-25T00:00:00Z"), changeFrequency: "weekly" as const, priority: path === "" ? 1 : path === "/blog" ? 0.9 : 0.6 }));
  return [...fixed, ...articles.map((article) => ({ url: `${base}/blog/${article.slug}`, lastModified: new Date(article.date + "T12:00:00Z"), changeFrequency: "monthly" as const, priority: 0.75 }))];
}
