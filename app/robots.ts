import type { MetadataRoute } from "next";
export default function robots(): MetadataRoute.Robots {
  return { rules: { userAgent: "*", allow: "/", disallow: ["/dashboard"] }, sitemap: "https://ummehiba-agency-hq.vercel.app/sitemap.xml", host: "https://ummehiba-agency-hq.vercel.app" };
}
