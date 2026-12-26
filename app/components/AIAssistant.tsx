"use client";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { usePathname } from "next/navigation";

const questions = [
  "What services do you offer?", "How much does a website cost?", "How long does a project take?",
  "Do you build mobile apps?", "What is an AI agent?", "Can you automate my workflows?",
  "Do you offer ongoing support?", "Where are you based?",
];
type Message = { role: "user" | "assistant"; content: string };
function ChatPanel({ fullPage = false }: { fullPage?: boolean }) {
  const [messages, setMessages] = useState<Message[]>([{ role: "assistant", content: "Hello. I can answer questions about our software engineering, SaaS and AI automation services. What would you like to know?" }]);
  const [question, setQuestion] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const endRef = useRef<HTMLDivElement>(null);
  useEffect(() => { endRef.current?.scrollIntoView({ behavior: "smooth", block: "nearest" }); }, [messages, busy]);
  async function ask(value: string) {
    const text = value.trim();
    if (!text || busy) return;
    setMessages((current) => [...current, { role: "user", content: text }]);
    setQuestion(""); setBusy(true); setError("");
    try {
      const response = await fetch("/api/ask", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ question: text }) });
      const data = await response.json() as { answer?: string; error?: string };
      if (!response.ok || !data.answer) throw new Error(data.error || "We could not answer right now. Please try again.");
      setMessages((current) => [...current, { role: "assistant", content: data.answer! }]);
    } catch (err) {
      setError(err instanceof Error ? err.message : "We could not answer right now. Please try again.");
    } finally { setBusy(false); }
  }
  function submit(event: FormEvent) { event.preventDefault(); void ask(question); }
  return <section className={fullPage ? "ask-panel ask-panel-page" : "ask-panel"} aria-label="Ummehiba AI assistant">
    <div className="ask-panel-head"><div><span className="ask-live-dot"/><strong>Ummehiba assistant</strong><small>Service information · AI-assisted</small></div><span className="ask-secure-label">PUBLIC Q&A</span></div>
    <div className="ask-messages" aria-live="polite" aria-relevant="additions">
      {messages.map((message, index) => <div key={index} className={`ask-message ${message.role}`}><span>{message.role === "assistant" ? "U" : "YOU"}</span><p>{message.content}</p></div>)}
      {busy && <div className="ask-message assistant"><span>U</span><p className="typing" aria-label="Assistant is typing"><i/><i/><i/></p></div>}
      {error && <p className="ask-error" role="alert">{error}</p>}
      <div ref={endRef}/>
    </div>
    <div className="ask-prompts"><span>COMMON QUESTIONS</span><div>{questions.map((item) => <button type="button" key={item} onClick={() => void ask(item)} disabled={busy}>{item}</button>)}</div></div>
    <form className="ask-input-row" onSubmit={submit}><label className="sr-only" htmlFor={fullPage ? "ask-page-input" : "ask-widget-input"}>Ask a question</label><input id={fullPage ? "ask-page-input" : "ask-widget-input"} value={question} onChange={(event) => setQuestion(event.target.value)} maxLength={1000} placeholder="Ask anything about our services..." disabled={busy}/><button type="submit" disabled={busy || !question.trim()} aria-label="Send question">↗</button></form>
    <p className="ask-disclaimer">Answers are informational. Project scope and pricing are confirmed in writing.</p>
  </section>;
}
export function AIAssistant({ mode = "floating" }: { mode?: "floating" | "page" }) {
  const pathname = usePathname();
  const [open, setOpen] = useState(false);
  if (mode === "floating" && pathname === "/ask") return null;
  if (mode === "page") return <div className="ask-page-wrap"><div className="ask-page-heading"><span className="blog-eyebrow">ASK / UMMEHIBA ENTERPRISES</span><h1>What would you like to know?</h1><p>Ask about services, project scope, delivery and practical AI automation.</p></div><ChatPanel fullPage/></div>;
  return <div className="ask-widget"><button type="button" className="ask-launcher" onClick={() => setOpen((value) => !value)} aria-expanded={open} aria-label={open ? "Close assistant" : "Open assistant"}>{open ? "×" : <span aria-hidden="true">✳</span>}</button>{open && <div className="ask-widget-window"><ChatPanel/></div>}</div>;
}
