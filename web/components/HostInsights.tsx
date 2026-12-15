"use client";
import { useEffect, useState } from "react";
import { Download } from "lucide-react";
import { call, compact, Failure, HostInsights } from "@/lib/api";
import { HostAlerts } from "./Alerts";
import FailureList from "./FailureList";
import { Page, Problem, ToneDot } from "./bits";

const DAYS = [1, 7, 30, 90];
const TONE = { ok: "ok", degraded: "warn", down: "bad", idle: "dim" } as const;
const OUTCOMES: [string, string][] = [["merged_clean", "Merged as written"], ["merged_edited", "Merged after changes"], ["closed", "Closed unmerged"]];
const FINISHES: Record<string, string> = { pull_request_opened: "Pull request opened", answered: "Question answered", no_changes: "No changes", failed: "Failed", paused: "Paused", stopped: "Stopped", unfinished: "Unfinished", draft_opened: "Draft opened" };
const pct = (n: number | null) => n === null ? "–" : `${(n * 100).toFixed(n === 1 || n === 0 ? 0 : 1)}%`;
const usd = (n: number | null) => n === null ? "–" : n < 0.01 ? `$${n.toFixed(4)}` : `$${n.toFixed(2)}`;
const secs = (n: number | null) => n === null ? "–" : n < 1 ? `< ${n} s` : n >= 3600 ? "> 5 min" : `< ${n} s`;
const kinds = (k: Record<string, number>) => Object.entries(k).sort((a, b) => b[1] - a[1]).map(([name, n]) => `${name.replace(/_/g, " ")} ${n}`).join(" · ");

const Stat = ({ name, value, note }: { name: string; value: string; note?: string }) => (
  <div className="rounded-xl bg-surface px-4 py-3"><dt className="text-xs text-faint">{name}</dt><dd className="mt-1 text-2xl font-semibold tabular-nums">{value}</dd>{note && <p className="mt-0.5 text-xs text-faint">{note}</p>}</div>);
const Section = ({ id, title, children }: { id: string; title: string; children: React.ReactNode }) => (
  <section aria-labelledby={id} className="mb-10"><h2 id={id} className="mb-3 text-sm font-semibold">{title}</h2>{children}</section>);

// How the Host is used and how it is doing, for its Admins. Counts and labels only: nothing a Task said or contains.
export default function HostInsightsPage() {
  const [days, setDays] = useState(7), [data, setData] = useState<HostInsights | null>(null), [error, setError] = useState("");
  useEffect(() => {
    const load = () => call<HostInsights>("GET", `/api/insights?days=${days}`).then((d) => { setData(d); setError(""); }).catch((e) => setError(e.message));
    load();
    const timer = setInterval(load, 30000);
    return () => clearInterval(timer);
  }, [days]);

  const [failures, setFailures] = useState<Failure[]>([]);
  useEffect(() => {
    const load = () => call<Failure[]>("GET", "/api/insights/failures").then(setFailures).catch(() => {});
    load();
    const timer = setInterval(load, 30000);
    return () => clearInterval(timer);
  }, []);

  const finished = data ? Object.values(data.tasks.finished).reduce((a, b) => a + b, 0) : 0;
  const worse = data?.integrations.filter((i) => i.status === "down" || i.status === "degraded") ?? [];
  return (
    <Page title="Host insights" wide>
      <div className="-mt-4 mb-8 flex flex-wrap items-center gap-3">
        <div role="group" aria-label="Period" className="flex gap-0.5 rounded-lg bg-side p-0.5">
          {DAYS.map((d) => <button key={d} aria-pressed={days === d} onClick={() => setDays(d)} className={`rounded-md px-3 py-1 text-[13px] ${days === d ? "bg-raised text-ink" : "text-faint hover:text-ink"}`}>{d === 1 ? "24 hours" : `${d} days`}</button>)}
        </div>
        <a href={`/api/insights/export.csv?days=${days}`} className="inline-flex h-8 items-center gap-1.5 rounded-md bg-raised px-3 text-[13px] hover:bg-line"><Download size={14} aria-hidden />Export daily CSV</a>
        {data && <span className="text-xs text-faint">Counts only, no Task text. Money is an estimate from public prices.</span>}
      </div>
      <Problem text={error} />
      {!data ? !error && <p className="text-faint">Loading…</p> : <>
        {worse.length > 0 && <p role="status" className="mb-8 rounded-xl border border-warn/60 bg-surface px-4 py-3 text-[13px]">
          {worse.map((i) => `${i.name} is ${i.status}`).join(" · ")}</p>}
        <dl className="mb-10 grid grid-cols-2 gap-3 md:grid-cols-4">
          <Stat name="Teammates" value={String(data.teammates.total)} note={`${data.teammates.active} active in this period`} />
          <Stat name="Tasks finished" value={String(finished)} note={`${data.teammates.sessions.started} ${data.teammates.sessions.started === 1 ? "sign-in" : "sign-ins"}`} />
          <Stat name="Estimated cost" value={usd(data.cost.usd)} note={data.cost.unpriced.length ? `no price for ${data.cost.unpriced.join(", ")}` : undefined} />
          <Stat name="Per merged pull request" value={usd(data.cost.per_merged_pr)} note={`${data.cost.merged} merged`} />
        </dl>

        <Section id="integrations" title="What the Host depends on">
          {data.integrations.length === 0 ? <p className="text-faint">Nothing has been called yet.</p> :
            <table className="w-full text-[13px]"><thead className="text-left text-xs text-faint"><tr><th className="py-2 font-normal">Integration</th><th className="font-normal">Now</th><th className="text-right font-normal">Calls</th><th className="text-right font-normal">Success</th><th className="text-right font-normal">p95</th><th className="pl-6 font-normal">Failures</th></tr></thead>
              <tbody className="divide-y divide-line/60">{data.integrations.map((i) => (
                <tr key={i.name}><td className="py-2">{i.name.replace(/_/g, " ")}</td>
                  <td><span className="inline-flex items-center gap-1.5"><ToneDot tone={TONE[i.status]} />{i.status === "idle" ? "quiet" : i.status}</span></td>
                  <td className="text-right tabular-nums">{compact(i.calls)}</td><td className="text-right tabular-nums">{pct(i.success_rate)}</td>
                  <td className="text-right tabular-nums text-dim">{secs(i.p95_seconds)}</td><td className="pl-6 text-dim">{kinds(i.failures) || "–"}</td></tr>))}</tbody></table>}
        </Section>

        <Section id="outcomes" title="How Tasks ended">
          <ul className="grid gap-x-10 gap-y-1 text-[13px] md:grid-cols-2">
            {Object.entries(data.tasks.finished).map(([s, n]) => <li key={s} className="flex justify-between py-1"><span>{FINISHES[s] ?? s.replace(/_/g, " ")}</span><span className="tabular-nums text-dim">{n}</span></li>)}
            {OUTCOMES.map(([k, name]) => <li key={k} className="flex justify-between py-1"><span>{name}</span><span className="tabular-nums text-dim">{data.tasks.pull_requests[k] ?? 0}</span></li>)}
          </ul>
        </Section>

        <Section id="models" title="Spend by model">
          {data.cost.models.length === 0 ? <p className="text-faint">No model calls yet.</p> :
            <table className="w-full text-[13px]"><thead className="text-left text-xs text-faint"><tr><th className="py-2 font-normal">Model</th><th className="text-right font-normal">In</th><th className="text-right font-normal">Cached</th><th className="text-right font-normal">Out</th><th className="text-right font-normal">Estimated</th></tr></thead>
              <tbody className="divide-y divide-line/60">{data.cost.models.map((m) => (
                <tr key={m.model}><td className="py-2">{m.model}</td><td className="text-right tabular-nums">{compact(m.input)}</td><td className="text-right tabular-nums text-dim">{compact(m.cached)}</td><td className="text-right tabular-nums">{compact(m.output)}</td><td className="text-right tabular-nums">{usd(m.usd)}</td></tr>))}</tbody></table>}
        </Section>

        <Section id="teammates" title="Teammates">
          <table className="w-full text-[13px]"><thead className="text-left text-xs text-faint"><tr><th className="py-2 font-normal">Teammate</th><th className="text-right font-normal">Tasks</th><th className="text-right font-normal">Merged</th><th className="text-right font-normal">Hours active</th></tr></thead>
            <tbody className="divide-y divide-line/60">{data.teammates.list.map((t) => (
              <tr key={t.login}><td className="py-2">{t.login}</td><td className="text-right tabular-nums">{t.tasks}</td><td className="text-right tabular-nums">{t.merged}</td><td className="text-right tabular-nums text-dim">{t.active_hours}</td></tr>))}</tbody></table>
          <p className="mt-3 text-xs text-faint">Sessions: {data.teammates.sessions.started} started, {data.teammates.sessions.ended} signed out, {data.teammates.sessions.expired} expired.{Object.keys(data.teammates.failures).length > 0 && <> Sign-in failures: {kinds(data.teammates.failures)}.</>}</p>
        </Section>
        <Section id="failures" title="What failed">
          <p className="mb-2 text-xs text-faint">Messages are cleaned of personal data before they are kept, and stay on the Host for 30 days. Nothing here says whose work it was.</p>
          <FailureList failures={failures} empty="Nothing has failed." />
        </Section>
        <HostAlerts />
      </>}
    </Page>
  );
}
