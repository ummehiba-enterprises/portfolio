import type { ReactNode } from "react";
import Link from "next/link";

function inline(text: string): ReactNode[] {
  const parts = text.split(/(\*\*[^*]+\*\*|\[[^\]]+\]\([^\)]+\))/g).filter(Boolean);
  return parts.map((part, index) => {
    const strong = part.match(/^\*\*(.+)\*\*$/);
    if (strong) return <strong key={index}>{strong[1]}</strong>;
    const link = part.match(/^\[([^\]]+)\]\(([^\)]+)\)$/);
    if (link) return link[2].startsWith("/") ? <Link key={index} href={link[2]}>{link[1]}</Link> : <a key={index} href={link[2]} rel="noopener noreferrer">{link[1]}</a>;
    return part;
  });
}
export function BlogContent({ markdown }: { markdown: string }) {
  const lines = markdown.split("\n");
  const nodes: ReactNode[] = [];
  let paragraph: string[] = [];
  let list: string[] = [];
  const flushParagraph = () => { if (paragraph.length) { nodes.push(<p key={`p-${nodes.length}`}>{inline(paragraph.join(" "))}</p>); paragraph = []; } };
  const flushList = () => { if (list.length) { nodes.push(<ul key={`ul-${nodes.length}`}>{list.map((item, i) => <li key={i}>{inline(item)}</li>)}</ul>); list = []; } };
  for (const line of lines) {
    const trimmed = line.trim();
    if (!trimmed) { flushParagraph(); flushList(); continue; }
    if (trimmed.startsWith("### ")) { flushParagraph(); flushList(); nodes.push(<h3 key={nodes.length}>{inline(trimmed.slice(4))}</h3>); continue; }
    if (trimmed.startsWith("## ")) { flushParagraph(); flushList(); nodes.push(<h2 key={nodes.length}>{inline(trimmed.slice(3))}</h2>); continue; }
    if (trimmed.startsWith("- ")) { flushParagraph(); list.push(trimmed.slice(2)); continue; }
    flushList(); paragraph.push(trimmed);
  }
  flushParagraph(); flushList();
  return <div className="article-body">{nodes}</div>;
}
