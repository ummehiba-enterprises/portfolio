import customWebsite from "../content/blog/custom-website-cost-2026.json";
import aiAgents from "../content/blog/ai-agents-small-business.json";
import clientPortal from "../content/blog/client-portal-vs-website.json";
import saasMvp from "../content/blog/saas-mvp-4-weeks.json";
import workflowAutomation from "../content/blog/workflow-automation-manual-processes.json";

export type BlogArticle = {
  slug: string; title: string; date: string; category: "AI" | "Web Dev" | "SaaS" | "Automation";
  tags: string[]; readTime: string; excerpt: string; description: string; body: string;
};
export const articles: BlogArticle[] = [
  customWebsite as BlogArticle, aiAgents as BlogArticle, clientPortal as BlogArticle,
  saasMvp as BlogArticle, workflowAutomation as BlogArticle,
];
export const categories = ["All", "AI", "Web Dev", "SaaS", "Automation"] as const;
export function getArticle(slug: string) { return articles.find((article) => article.slug === slug); }
export function formatArticleDate(date: string) {
  return new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "long", year: "numeric", timeZone: "UTC" }).format(new Date(date + "T12:00:00Z"));
}
