"use client";
import { useEffect, useState } from "react";
import { AlertRule, AlertSettings, call } from "@/lib/api";
import { Button, Problem, field } from "./bits";

// the person sees percents as 0 to 100 and a window in minutes; the server keeps fractions and seconds
const scale = (r: AlertRule) => r.unit === "percent" ? 100 : 1;
const unitName = (r: AlertRule) => ({ percent: "%", seconds: "s", dollars: "$", count: "" } as Record<string, string>)[r.unit ?? ""] ?? "";

function Rule({ rule, save, windowed }: { rule: AlertRule; save: (body: object) => void; windowed: boolean }) {
  const [level, setLevel] = useState(rule.level === null ? "" : String(+(rule.level * scale(rule)).toPrecision(6)));
  const [window, setWindow] = useState(rule.window ? String(rule.window / 60) : "");
  const edit = rule.kind === "level";
  const commit = () => {
    const body: Record<string, unknown> = { id: rule.id };
    if (level.trim() !== "" && edit && Number(level) !== (rule.level ?? NaN) * scale(rule)) body.level = Number(level) / scale(rule);
    if (windowed && window.trim() !== "" && Number(window) * 60 !== rule.window) body.window = Number(window) * 60;
    if (Object.keys(body).length > 1) save(body);
  };
  return (
    <li className="relative flex flex-wrap items-center gap-x-4 gap-y-2 px-4 py-3">
      {/* relative: the sr-only labels are absolute, and would otherwise stretch the page past its scroll box */}
      <label className="flex min-w-0 flex-1 items-center gap-3">
        <input type="checkbox" checked={rule.enabled} disabled={edit && rule.level === null && level.trim() === ""} onChange={(e) => save({ id: rule.id, enabled: e.target.checked })} />
        <span>{rule.label}</span>
      </label>
      {edit && <label className="flex items-center gap-1.5 text-dim"><span className="sr-only">Level for {rule.label}</span>
        <input inputMode="decimal" value={level} onChange={(e) => setLevel(e.target.value)} onBlur={commit} placeholder="set" className={`${field} !w-20 !py-1.5 text-right`} />{unitName(rule)}</label>}
      {windowed && !!rule.window && <label className="flex items-center gap-1.5 text-dim"><span className="sr-only">Window for {rule.label}</span>over
        <input inputMode="numeric" value={window} onChange={(e) => setWindow(e.target.value)} onBlur={commit} className={`${field} !w-20 !py-1.5 text-right`} />min</label>}
    </li>
  );
}

function Rules({ rules, post, windowed }: { rules: AlertRule[]; post: (path: string, body: object) => Promise<void>; windowed: boolean }) {
  return <ul className="divide-y divide-line rounded-xl bg-surface">
    {rules.map((r) => <Rule key={`${r.id}-${r.level}-${r.window}`} rule={r} windowed={windowed} save={(b) => post("rule", b)} />)}
  </ul>;
}

function useAlerts() {
  const [data, setData] = useState<AlertSettings | null>(null), [error, setError] = useState(""), [note, setNote] = useState("");
  useEffect(() => { call<AlertSettings>("GET", "/api/alerts").then(setData).catch((e) => setError(e.message)); }, []);
  const post = async (path: string, body: object) => {
    setError(""); setNote("");
    try { setData(await call<AlertSettings>("POST", `/api/alerts/${path}`, body)); if (path === "test") setNote("Test message sent."); }
    catch (x) { setError((x as Error).message); }
  };
  return { data, error, note, post };
}

// Settings: where this person hears of their own Tasks, and which things they want to hear of
export function OwnerAlerts() {
  const { data, error, note, post } = useAlerts();
  const [hook, setHook] = useState("");
  if (!data && !error) return null;
  return (
    <section className="mb-12" aria-labelledby="alerts">
      <h2 id="alerts" className="mb-1 text-base font-semibold">Slack alerts</h2>
      <p className="mb-4 text-dim">A message holds a kind, a number and a link, never what a Task says. Add a Slack incoming webhook; it is encrypted on the server.</p>
      <form className="mb-4 flex flex-wrap gap-2" onSubmit={(e) => { e.preventDefault(); post("hook", { hook }).then(() => setHook("")); }}>
        <input type="password" autoComplete="off" aria-label="Slack webhook" value={hook} onChange={(e) => setHook(e.target.value)}
          placeholder={data?.hook ? "A webhook is set. Paste another to replace it" : "https://hooks.slack.com/services/…"} className={`${field} min-w-0 flex-1`} />
        <Button type="submit" disabled={!hook.trim()}>Save</Button>
        <Button type="button" disabled={!data?.hook} onClick={() => post("test", {})}>Send test alert</Button>
        <Button type="button" disabled={!data?.hook} onClick={() => post("hook", { hook: "" })}>Remove</Button>
      </form>
      {data && <Rules rules={data.rules} post={post} windowed={false} />}
      <div className="mt-2"><Problem text={error} />{note && <p className="text-sm text-dim">{note}</p>}</div>
    </section>
  );
}

// Host insights: the Host's own rules, for an Admin
export function HostAlerts() {
  const { data, error, note, post } = useAlerts();
  if (!data?.host) return error ? <Problem text={error} /> : null;
  return (
    <section aria-labelledby="host-alerts" className="mb-10">
      <h2 id="host-alerts" className="mb-1 text-sm font-semibold">Alert rules</h2>
      <p className="mb-3 text-xs text-faint">{data.host.hook ? "Sent to the Host's Slack webhook. A rule speaks after two bad checks, once when it recovers, then keeps quiet for an hour unless it gets worse." : "No Slack webhook is set (SLACK_ADMIN_WEBHOOK), so nothing is sent."}</p>
      <Rules rules={data.host.rules} post={post} windowed />
      <div className="mt-3 flex items-center gap-3"><Button disabled={!data.host.hook} onClick={() => post("test", { host: true })}>Send test alert</Button><Problem text={error} />{note && <span className="text-sm text-dim">{note}</span>}</div>
    </section>
  );
}
