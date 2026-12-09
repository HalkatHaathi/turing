"use client";
import { useEffect, useState } from "react";
import { call, ContextItem } from "@/lib/api";
import { Button, field, Page, Problem, ToneDot } from "./bits";

const tone = (s: string) => s === "ready" ? "ok" : s === "failed" ? "bad" : "warn";

export default function Context() {
  const [repo, setRepo] = useState(""), [title, setTitle] = useState(""), [text, setText] = useState("");
  const [items, setItems] = useState<ContextItem[] | null>(null), [error, setError] = useState("");
  useEffect(() => { setRepo(localStorage.getItem("repo") ?? ""); }, []);
  const load = (name: string) => name ? call<ContextItem[]>("GET", `/api/context?repo=${encodeURIComponent(name)}`).then(setItems).catch((e) => setError(e.message)) : setItems(null);
  useEffect(() => { load(repo); }, [repo]);
  // indexing happens in the background: look again until nothing waits
  useEffect(() => {
    if (!items?.some((i) => i.state === "waiting" || i.state === "indexing")) return;
    const timer = setTimeout(() => load(repo), 1500);
    return () => clearTimeout(timer);
  }, [items]);
  const add = async (e: React.FormEvent) => {
    e.preventDefault(); setError("");
    try { setItems(await call<ContextItem[]>("POST", "/api/context", { repo, title, text })); setTitle(""); setText(""); }
    catch (x) { setError((x as Error).message); }
  };
  return (
    <Page title="Context">
      <p className="-mt-5 mb-8 text-dim">Text you add here is shown to the agent in every later Task on the repository, as the passages that best match the request.</p>
      <form onSubmit={add} className="mb-10 grid gap-3">
        <input className={field} placeholder="Repository, as owner/name" aria-label="Repository" value={repo} onChange={(e) => setRepo(e.target.value.trim())} required />
        <input className={field} placeholder="Title (optional)" aria-label="Title" value={title} onChange={(e) => setTitle(e.target.value)} />
        <textarea className={`${field} min-h-40`} placeholder="What the agent should know" aria-label="Text" value={text} onChange={(e) => setText(e.target.value)} required />
        <div><Button primary>Add</Button></div>
        <Problem text={error} />
      </form>
      <section aria-labelledby="items">
        <h2 id="items" className="mb-2 text-xs text-faint">Items of this repository</h2>
        <ul className="divide-y divide-line rounded-2xl bg-surface">
          {items === null ? <li className="px-4 py-3 text-faint">Give a repository to see its items.</li> : items.length === 0 ? <li className="px-4 py-4 text-dim">None yet.</li>
            : items.map((i) => (
              <li key={i.id} className="flex items-center gap-3 px-4 py-3">
                <ToneDot tone={tone(i.state)} />
                <span className="min-w-0 flex-1"><span className="block truncate font-medium">{i.title}</span>
                  <span className="block truncate text-xs text-faint">{i.state}{i.reason ? `: ${i.reason}` : ""} · added by {i.added_by}</span></span>
              </li>))}
        </ul>
      </section>
    </Page>
  );
}
