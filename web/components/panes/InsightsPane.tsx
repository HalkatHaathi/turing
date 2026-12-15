"use client";
import { useEffect, useState } from "react";
import { call, compact, Insights, LIVE } from "@/lib/api";
import FailureList from "../FailureList";
import { useLive } from "./context";

const OUTCOME: Record<string, { text: string; tone: string; hint: string }> = {
  merged_clean: { text: "Merged as the agent wrote it", tone: "text-ok", hint: "Every pull request was merged with no commit from a person" },
  merged_edited: { text: "Merged after changes", tone: "text-ok", hint: "A person added commits, or one of several pull requests was closed" },
  closed: { text: "Closed without merging", tone: "text-bad", hint: "The pull request was closed and not merged" },
  open: { text: "Waiting for a decision", tone: "text-warn", hint: "The pull request is open; GitHub is asked about it every 10 minutes" },
  failed: { text: "Failed before a pull request", tone: "text-bad", hint: "The Task ended with an error and opened no pull request" },
  no_changes: { text: "Made no changes", tone: "text-dim", hint: "The agent finished without changing anything" },
};
const length = (s: number) => s < 90 ? `${Math.round(s)} s` : s < 5400 ? `${Math.round(s / 60)} min` : `${(s / 3600).toFixed(1)} h`;
const date = (t: number) => new Date(t * 1000).toLocaleDateString();

// What this Task did and cost. Only its Owner sees it; the money is an estimate from a public price list, or a price they set.
export default function InsightsPane() {
  const { task } = useLive();
  const [v, setV] = useState<Insights | null>(null), [missing, setMissing] = useState(false);
  const live = LIVE.includes(task.status);
  useEffect(() => {
    const load = () => call<Insights>("GET", `/api/tasks/${task.id}/insights`).then(setV).catch(() => setMissing(true));
    load();
    if (!live) return;
    const t = setInterval(load, 4000);
    return () => clearInterval(t);
  }, [task.id, task.updated, live]);

  if (missing) return <p className="p-6 text-center text-dim">Only the person who started this Task sees its insights.</p>;
  if (!v) return <p className="p-4 text-faint">Loading…</p>;
  const outcome = v.outcome ? OUTCOME[v.outcome] : null;
  const rows: [string, string, string?][] = [
    ["Steps", String(v.steps), "Model replies so far"],
    ["Time", v.seconds ? length(v.seconds) : "–", "From the first event to the latest"],
    ["Tokens in", `${compact(v.tokens.input)} (${compact(v.tokens.cached)} cached)`],
    ["Tokens out", compact(v.tokens.output)],
    ["Cache hits", v.cache_hit === null ? "–" : `${Math.round(v.cache_hit * 100)}% of input`, "How much of what was sent the Provider already had"],
    ["Tool calls", `${v.tool_calls}${v.tool_errors ? `, ${v.tool_errors} with an error` : ""}`],
    ["Approvals asked", `${v.approvals.asked}${v.approvals.rejected ? `, ${v.approvals.rejected} rejected` : ""}`],
    ["Context summarised", `${v.tokens.compactions} ${v.tokens.compactions === 1 ? "time" : "times"}`],
  ];
  return (
    <div className="h-full overflow-y-auto">
      <div className="mx-auto flex max-w-xl flex-col gap-8 px-4 py-5">
        <section aria-labelledby="cost">
          <h2 id="cost" className="text-sm font-semibold">Cost</h2>
          {v.cost ? <>
            <p className="mb-1 mt-1 flex flex-wrap items-baseline gap-x-2 tabular-nums"><span className="text-2xl font-semibold">≈ ${v.cost.usd < 0.01 ? v.cost.usd.toFixed(4) : v.cost.usd.toFixed(2)}</span><span className="text-xs text-faint">estimated · {v.model}</span></p>
            <p className="text-xs text-faint">{v.cost.source === "yours" ? "At the price you set" : "At the price in a public list"}, as of {date(v.cost.price_date)}. The Provider's own bill is what counts.</p></>
            : <p className="mt-1 text-dim">{v.model ? `No price is known for ${v.model}, so only tokens are shown.` : "The model of this Task is not known (its Provider may have been removed), so only tokens are shown."}</p>}
        </section>
        <section aria-labelledby="outcome">
          <h2 id="outcome" className="text-sm font-semibold">Outcome</h2>
          {outcome ? <p className={`mt-1 ${outcome.tone}`} title={outcome.hint}>{outcome.text}</p> : <p className="mt-1 text-dim">Not decided yet.</p>}
        </section>
        <section aria-labelledby="figures">
          <h2 id="figures" className="text-sm font-semibold">This Task</h2>
          <dl className="mt-2 divide-y divide-line/60 text-[13px]">
            {rows.map(([name, value, hint]) => <div key={name} className="flex items-center justify-between gap-3 py-2" title={hint}><dt>{name}</dt><dd className="tabular-nums text-dim">{value}</dd></div>)}
          </dl>
        </section>
        <section aria-labelledby="failures">
          <h2 id="failures" className="mb-1 text-sm font-semibold">What failed</h2>
          <FailureList failures={v.failures ?? []} empty="Nothing has failed in this Task." />
        </section>
      </div>
    </div>
  );
}
