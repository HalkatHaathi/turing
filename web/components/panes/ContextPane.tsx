"use client";
import { useCallback, useEffect, useState } from "react";
import { FilePlus, FileText, Folder, Plus, Trash2 } from "lucide-react";
import { call, compact, ContextItem, ContextUse } from "@/lib/api";
import { Problem, ToneDot } from "../bits";
import { useLive } from "./context";

const SWATCH: Record<string, string> = { messages: "bg-accent", items: "bg-ok", notes: "bg-warn", tools: "bg-info", system: "bg-faint" };
const HINT: Record<string, string> = {
  messages: "The conversation and every tool result so far",
  items: "Passages of Context items that matched the request",
  notes: "The repository's own notes for agents",
  tools: "What the agent can call",
  system: "The rules every Task starts with",
};
const tone = (s: string) => s === "ready" ? "ok" : s === "failed" ? "bad" : "warn";
const pct = (n: number, of: number) => of ? `${(n / of * 100).toFixed(1)}%` : "0%";

// What the agent carries in its head for this Task, and what it was told to know. The total follows the model's own count; the split between parts is estimated.
export default function ContextPane() {
  const { task } = useLive();
  const [use, setUse] = useState<ContextUse | null>(null), [items, setItems] = useState<ContextItem[]>([]), [repoItems, setRepoItems] = useState<number | null>(null);
  const [error, setError] = useState(""), [adding, setAdding] = useState(false), [title, setTitle] = useState(""), [text, setText] = useState(""), [name, setName] = useState("");
  const live = task.status === "queued" || task.status === "running";

  const load = useCallback(() => {
    call<ContextUse>("GET", `/api/tasks/${task.id}/usage`).then(setUse).catch(() => {});
    call<ContextItem[]>("GET", `/api/tasks/${task.id}/context`).then(setItems).catch(() => {});
    call<ContextItem[]>("GET", `/api/context?repo=${encodeURIComponent(task.repo)}`).then((r) => setRepoItems(r.length)).catch(() => setRepoItems(null));
  }, [task.id, task.repo]);
  useEffect(() => { load(); if (!live) return; const t = setInterval(load, 4000); return () => clearInterval(t); }, [load, live, task.updated]);

  const guard = async (what: () => Promise<unknown>) => { setError(""); try { await what(); load(); } catch (e) { setError((e as Error).message); } };
  const add = (e: React.FormEvent) => { e.preventDefault(); guard(async () => {
    await call("POST", `/api/tasks/${task.id}/context`, { title, text, name: name || undefined }); setTitle(""); setText(""); setName(""); setAdding(false); }); };
  const pick = async (file?: File) => { if (!file) return; setText(await file.text()); setName(file.name); if (!title) setTitle(file.name); };

  const used = use ? use.parts.reduce((n, p) => n + p.tokens, 0) : 0, window = use?.window ?? 0, free = Math.max(0, window - used);
  const at = use ? Math.round(window * use.compact_at) : 0;
  const parts = use ? [...use.parts].sort((a, b) => b.tokens - a.tokens) : [];

  return (
    <div className="h-full overflow-y-auto">
      <div className="mx-auto flex max-w-xl flex-col gap-8 px-4 py-5">
        <section aria-labelledby="window">
          <h2 id="window" className="text-sm font-semibold">Context window</h2>
          {use && <p className="mb-3 mt-1 flex flex-wrap items-baseline gap-x-2 tabular-nums"><span className="text-2xl font-semibold">{pct(used, window)}</span><span className="text-xs text-faint">used · {compact(used)} of {compact(window)} tokens</span></p>}
          {!use ? <p className="text-faint">Loading…</p> : <>
            <div role="img" aria-label={`${pct(used, window)} of the context window is used`} className="relative flex h-2.5 overflow-hidden rounded-full bg-side">
              {parts.map((p) => <span key={p.key} title={`${p.label}: ${p.tokens.toLocaleString()} tokens`} className={SWATCH[p.key]} style={{ width: `${Math.min(100, p.tokens / window * 100)}%`, minWidth: p.tokens ? 3 : 0 }} />)}
              <span aria-hidden className="absolute inset-y-0 w-px bg-ink/70" style={{ left: `${use.compact_at * 100}%` }} />
            </div>
            <p className="mt-2 text-xs text-faint">The line marks where older steps start to be summarised, at {compact(at)}{use.compactions > 0 && <> · summarised {use.compactions} {use.compactions === 1 ? "time" : "times"} so far</>}</p>
            <ul className="mt-4 divide-y divide-line/60 text-[13px]">
              {parts.map((p) => (
                <li key={p.key} className="flex items-center gap-3 py-2" title={HINT[p.key]}>
                  <span aria-hidden className={`size-2.5 shrink-0 rounded-[3px] ${SWATCH[p.key]}`} />
                  <span className="min-w-0 flex-1 truncate">{p.label}</span>
                  <span className="w-14 text-right tabular-nums">{compact(p.tokens)}</span>
                  <span className="w-12 text-right tabular-nums text-faint">{pct(p.tokens, window)}</span>
                </li>))}
              <li className="flex items-center gap-3 py-2 text-faint">
                <span aria-hidden className="size-2.5 shrink-0 rounded-[3px] bg-line" /><span className="flex-1">Free space</span>
                <span className="w-14 text-right tabular-nums">{compact(free)}</span><span className="w-12 text-right tabular-nums">{pct(free, window)}</span>
              </li>
            </ul></>}
        </section>

        <section aria-labelledby="mine">
          <div className="mb-2 flex items-center justify-between gap-3">
            <h2 id="mine" className="text-sm font-semibold">This Task’s memory</h2>
            {task.mine && !adding && <button onClick={() => setAdding(true)} className="inline-flex h-7 items-center gap-1.5 rounded-md bg-raised px-2.5 text-xs hover:bg-line"><Plus size={13} aria-hidden />Add</button>}
          </div>
          <p className="mb-3 text-xs text-faint">Notes and files only this Task sees. They are searched when the agent needs them.</p>
          <Problem text={error} />
          {adding && (
            <form onSubmit={add} className="mb-3 grid gap-2 rounded-xl border border-line bg-surface p-3">
              <input aria-label="Title" placeholder="Title (optional)" value={title} onChange={(e) => setTitle(e.target.value)} className="h-9 rounded-lg bg-side px-3 outline-none placeholder:text-faint" />
              <textarea aria-label="Text" required rows={5} placeholder="What the agent should know" value={text} onChange={(e) => setText(e.target.value)} className="resize-y rounded-lg bg-side px-3 py-2 outline-none placeholder:text-faint" />
              <div className="flex flex-wrap items-center gap-2">
                <label className="inline-flex h-8 cursor-pointer items-center gap-1.5 rounded-md bg-raised px-2.5 text-xs hover:bg-line"><FilePlus size={13} aria-hidden />{name || "Use a file"}
                  <input type="file" aria-label="Choose a file" className="sr-only" onChange={(e) => pick(e.target.files?.[0])} /></label>
                <span className="flex-1" />
                <button type="button" onClick={() => { setAdding(false); setText(""); setTitle(""); setName(""); }} className="h-8 px-2.5 text-xs text-dim hover:text-ink">Cancel</button>
                <button className="h-8 rounded-md bg-accent px-3 text-xs font-medium text-side hover:brightness-110">Add to this Task</button>
              </div>
              <p className="text-xs text-faint">Files named .env, or holding private keys, are refused. Secrets inside an ordinary file are not detected.</p>
            </form>)}
          {items.length === 0 && !adding ? <p className="rounded-xl border border-dashed border-line px-4 py-5 text-center text-xs text-faint">Nothing yet.{task.mine ? " Add what this Task needs that the repository does not hold." : ""}</p>
            : <ul className="divide-y divide-line/60 rounded-xl bg-surface">
              {items.map((i) => (
                <li key={i.id} className="flex items-center gap-3 px-3 py-2.5">
                  <FileText size={15} className="shrink-0 text-faint" aria-hidden />
                  <span className="min-w-0 flex-1"><span className="block truncate">{i.title}</span>
                    <span className="flex items-center gap-1.5 text-xs text-faint"><ToneDot tone={tone(i.state)} />{i.state}{i.reason ? `: ${i.reason}` : ""} · {compact(Math.ceil(i.chars / 4))} tokens</span></span>
                  {i.can_change && <button aria-label={`Delete ${i.title}`} title="Delete" onClick={() => guard(() => call("POST", `/api/context/${i.id}/remove`, {}))} className="rounded-md p-1.5 text-faint hover:bg-raised hover:text-bad"><Trash2 size={14} /></button>}
                </li>))}
            </ul>}
        </section>

        <section aria-labelledby="repo">
          <h2 id="repo" className="mb-2 text-sm font-semibold">The repository’s memory</h2>
          <a href={`#/context/${task.repo}`} className="flex items-center gap-3 rounded-xl bg-surface px-3 py-3 hover:bg-raised">
            <Folder size={16} className="shrink-0 text-faint" aria-hidden />
            <span className="min-w-0 flex-1"><span className="block truncate">{task.repo}</span>
              <span className="block text-xs text-faint">{repoItems === null ? "Shared with every Task on it" : `${repoItems} ${repoItems === 1 ? "item" : "items"}, shared with every Task on it`}</span></span>
            <span className="text-xs text-dim">Manage</span>
          </a>
        </section>
      </div>
    </div>
  );
}
