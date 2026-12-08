"use client";
import { useEffect, useState } from "react";
import { call, shortName } from "@/lib/api";
import { parse } from "@/lib/diff";

const CAP = 400;
const bg = { add: "bg-ok/10", del: "bg-bad/10", ctx: "", hunk: "bg-raised text-faint" };

export default function Diff({ id, version }: { id: string; version: string }) {
  const [groups, setGroups] = useState<{ repo: string; files: ReturnType<typeof parse> }[] | null>(null);
  const [viewed, setViewed] = useState<Record<string, boolean>>({}), [all, setAll] = useState<Record<string, boolean>>({});
  useEffect(() => {
    call<{ patch: string; repos: { repo: string; patch: string }[] }>("GET", `/api/tasks/${id}/changes`)
      .then((r) => setGroups(r.repos.map((g) => ({ repo: g.repo, files: parse(g.patch) })).filter((g) => g.files.length))).catch(() => setGroups([]));
  }, [id, version]);

  if (groups === null) return <p className="p-6 text-faint">Loading…</p>;
  if (!groups.length) return <p className="p-6 text-dim">No changes saved for this session yet.</p>;
  return (
    <div className="flex flex-col gap-6 p-4">
      {groups.map((g) => (
        <div key={g.repo} className="flex flex-col gap-4">
          {groups.length > 1 && <h3 className="flex items-baseline justify-between text-sm font-medium">{shortName(g.repo)}
            <span className="text-xs tabular-nums"><span className="text-ok">+{g.files.reduce((n, f) => n + f.added, 0)}</span> <span className="text-bad">−{g.files.reduce((n, f) => n + f.removed, 0)}</span></span></h3>}
      {g.files.map((f) => {
        const done = viewed[`${g.repo}:${f.path}`], more = f.lines.length > CAP && !all[`${g.repo}:${f.path}`];
        return (
          <section key={f.path} aria-label={f.path} className="overflow-hidden rounded-xl ring-1 ring-line">
            <header className="flex items-center gap-3 bg-surface px-4 py-2.5">
              <span className="min-w-0 flex-1 truncate font-mono text-[13px]">{f.path}</span>
              <span className="text-xs tabular-nums"><span className="text-ok">+{f.added}</span> <span className="text-bad">−{f.removed}</span></span>
              <button aria-pressed={!!done} onClick={() => setViewed({ ...viewed, [`${g.repo}:${f.path}`]: !done })}
                className={`rounded-full px-3 py-1 text-xs ${done ? "bg-line text-ink" : "bg-raised text-dim hover:text-ink"}`}>{done ? "Viewed" : "Mark as viewed"}</button>
            </header>
            {!done && (
              <div className="overflow-x-auto bg-ground font-mono text-[12.5px] leading-5">
                {(more ? f.lines.slice(0, CAP) : f.lines).map((l, i) => (
                  <div key={i} className={`flex min-w-max ${bg[l.kind]}`}>
                    <span aria-hidden className="w-10 shrink-0 select-none pr-2 text-right text-faint tabular-nums">{l.old ?? ""}</span>
                    <span aria-hidden className="w-10 shrink-0 select-none pr-2 text-right text-faint tabular-nums">{l.next ?? ""}</span>
                    <span aria-hidden className="w-4 shrink-0 select-none text-faint">{l.kind === "add" ? "+" : l.kind === "del" ? "−" : ""}</span>
                    <span className="whitespace-pre pr-4">{l.text}</span>
                  </div>))}
                {more && <button onClick={() => setAll({ ...all, [`${g.repo}:${f.path}`]: true })} className="w-full bg-surface py-2 text-xs text-dim hover:text-ink">Show all {f.lines.length} lines</button>}
              </div>)}
          </section>);
      })}
        </div>))}
    </div>
  );
}
