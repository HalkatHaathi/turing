"use client";
import { useCallback, useEffect, useState } from "react";
import { RefreshCw } from "lucide-react";
import { call } from "@/lib/api";
import { useLive } from "./context";

type Line = { graph: string; sha: string; subject: string; author: string; when: string; refs: string[] };
type Graph = { repo: string; default: string; working: string | null; base: string | null; at: string | null; pushed: boolean; lines: Line[] };
const LANES = ["text-accent", "text-ok", "text-warn", "text-bad", "text-dim"]; // one colour per column of git's own drawing

const drawn = (graph: string) => [...graph].map((c, i) => <span key={i} className={LANES[Math.floor(i / 2) % LANES.length]}>{c === "*" ? "●" : c === "|" ? "│" : c}</span>);

export default function Branches() {
  const { task } = useLive();
  const [graphs, setGraphs] = useState<Graph[] | null>(null), [error, setError] = useState(""), [busy, setBusy] = useState(false);
  const load = useCallback(async () => {
    setBusy(true);
    try { setGraphs(await call<Graph[]>("GET", `/api/tasks/${task.id}/branches`)); setError(""); }
    catch (e) { setError((e as Error).message); }
    setBusy(false);
  }, [task.id]);
  useEffect(() => { load(); }, [load, task.status]); // each look asks GitHub, so not on a timer

  return (
    <div className="h-full overflow-auto p-3 text-[13px]">
      <button onClick={load} disabled={busy} className="mb-3 inline-flex items-center gap-1.5 rounded-md bg-raised px-2.5 py-1 text-xs hover:bg-line disabled:opacity-50">
        <RefreshCw size={12} className={busy ? "animate-spin" : ""} aria-hidden />Refresh</button>
      {error && <p role="alert" className="mb-3 text-bad">{error}</p>}
      {!graphs && !error && <p className="text-faint">Reading the branches…</p>}
      {graphs?.map((g) => (
        <section key={g.repo} aria-label={`Branches of ${g.repo}`} className="mb-5">
          <p className="mb-1 font-medium">{graphs.length > 1 ? `${g.repo} · ` : ""}{g.working
            ? <>Working on <code className="text-accent">{g.working}</code></> : <>Reading <code className="text-accent">{g.default}</code></>}</p>
          <p className="mb-3 text-xs text-faint">{g.working && <>{g.base === g.working ? "Committing straight to it, from" : "From"} <code>{g.base ?? g.default}</code>{g.at ? ` at ${g.at.slice(0, 7)}` : ""} · {g.pushed ? "pushed" : "not pushed yet"} · </>}default branch <code>{g.default}</code></p>
          <ol className="font-mono text-xs leading-5">
            {g.lines.map((l, i) => {
              const here = !!l.sha && !!g.at?.startsWith(l.sha);
              return (
                <li key={i} className={`flex gap-2 whitespace-pre rounded px-1 ${here ? "bg-raised" : ""}`}>
                  <span aria-hidden className="shrink-0">{drawn(l.graph)}</span>
                  {l.sha && <>
                    <span className="shrink-0 text-faint">{l.sha}</span>
                    {l.refs.map((r) => <span key={r} className={`shrink-0 rounded px-1 ${r === g.working ? "bg-accent text-side" : "bg-line text-ink"}`}>{r}</span>)}
                    {here && <span className="shrink-0 text-accent">◀ {g.working ? "work started here" : "reading this"}</span>}
                    <span className="min-w-0 truncate font-sans" title={`${l.author}, ${l.when}`}>{l.subject}</span>
                  </>}
                </li>);
            })}
          </ol>
        </section>))}
    </div>
  );
}
