"use client";
import { useEffect, useState } from "react";
import { call } from "@/lib/api";
import { Button, field, Page, Problem, ToneDot } from "./bits";

type Conn = { id: number; name: string; url: string; added_by: string; status: string; reason: string | null; tools: string[]; allowed: string[]; can_remove: boolean; can_allow: boolean; oauth: boolean };
type Call = { tool: string; task_id: string | null; creator: string | null; at: number; unasked: boolean; outcome: string };
type Conns = { connectors: Conn[]; allow_private: boolean; owner: boolean };

// One repository's Connectors (remote MCP servers): used on its Memory page and on the Connectors page.
export default function Connectors({ repo }: { repo: string }) {
  const [conns, setConns] = useState<Conns | null>(null), [cn, setCn] = useState({ name: "", url: "", token: "", ok: false, oauth: false, id: "", secret: "" }), [adding, setAdding] = useState(false), [calls, setCalls] = useState<{ id: number; list: Call[] } | null>(null);
  const [error, setError] = useState("");
  const load = () => call<Conns>("GET", `/api/connectors?repo=${encodeURIComponent(repo)}`).then(setConns).catch((e) => { setConns(null); setError(e.message); });
  useEffect(() => { setCalls(null); setError(""); load(); }, [repo]);
  const guard = async (what: () => Promise<unknown>) => { setError(""); try { await what(); await load(); } catch (x) { setError((x as Error).message); } };
  if (!conns) return <Problem text={error} />;
  return (
    <section aria-labelledby="connectors" className="mb-8">
        <h2 id="connectors" className="mb-2 text-sm font-semibold">Connectors</h2>
        <p className="mb-2 text-sm text-dim">Outside services (MCP servers) this repository's Tasks can use. Every call waits for the Task creator's approval.</p>
        <Problem text={error} />
        <ul className="divide-y divide-line rounded-2xl bg-surface">
          {conns.connectors.length === 0 ? <li className="px-4 py-4 text-dim">None yet.</li> : conns.connectors.map((c) => (
            <li key={c.id} className="grid gap-1 px-4 py-3">
              <div className="flex items-center gap-3"><ToneDot tone={c.status === "connected" ? "ok" : c.status === "unreachable" ? "bad" : "warn"} />
                <span className="font-medium">{c.name}</span><span className="text-sm text-dim">{c.status === "needs reconnecting" ? `Needs reconnecting (${c.added_by})` : c.status}</span>
                <span className="flex-1" />
                {c.status === "needs reconnecting" && c.can_allow && (c.oauth ?
                  <button className="text-sm font-medium underline" onClick={() => guard(async () => { const r = await call<{ authorize: string }>("POST", `/api/connectors/${c.id}/reconnect`, {}); window.location.href = r.authorize; })}>Reconnect</button> :
                  <form className="flex items-center gap-2" onSubmit={(e) => { e.preventDefault(); const token = new FormData(e.currentTarget).get("token"); guard(() => call("POST", `/api/connectors/${c.id}/reconnect`, { token })); }}>
                    <input name="token" type="password" autoComplete="off" aria-label="New token" placeholder="New token" className={`${field} w-40`} /><button className="text-sm font-medium underline">Reconnect</button></form>)}
                <button className="text-sm text-dim underline" onClick={() => guard(() => call("POST", `/api/connectors/${c.id}/check`, {}))}>Check</button>
                {c.can_remove && <button className="text-sm text-dim hover:text-bad" onClick={() => guard(() => call("POST", `/api/connectors/${c.id}/remove`, {}))}>Remove</button>}</div>
              <p className="text-xs text-faint">{c.url} · connected by {c.added_by}{c.reason ? ` · ${c.reason}` : ""}</p>
              {c.tools.length === 0 ? <p className="text-xs text-faint">Tools: none</p> : <ul className="grid gap-0.5 text-xs text-faint">
                {c.tools.map((tool) => <li key={tool} className="flex items-center gap-2"><span>{tool}</span>
                  {c.can_allow ? <label className="flex items-center gap-1"><input type="checkbox" checked={c.allowed.includes(tool)}
                    onChange={(e) => guard(() => call("POST", `/api/connectors/${c.id}/allow`, { tool, allow: e.target.checked }))} />allow without asking</label>
                    : c.allowed.includes(tool) && <span>(allowed without asking)</span>}</li>)}</ul>}
              {c.can_remove && <button className="justify-self-start text-xs text-dim underline" onClick={() => call<Call[]>("GET", `/api/connectors/${c.id}/calls`).then((list) => setCalls({ id: c.id, list })).catch((e) => setError(e.message))}>Show calls</button>}
              {calls?.id === c.id && <ul className="text-xs text-dim">{calls.list.length === 0 ? <li>No calls yet.</li> : calls.list.map((k, n) => <li key={n}>{new Date(k.at * 1000).toLocaleString()} · {k.tool} · Task {k.task_id} by {k.creator ?? "unknown"} · {k.unasked ? "allowed without asking" : "approved"} · {k.outcome}</li>)}</ul>}
            </li>))}
        </ul>
        {!adding ? <button className="mt-2 text-sm text-dim underline" onClick={() => setAdding(true)}>Add a Connector</button> :
          <form className="mt-2 grid gap-2 rounded-2xl bg-surface p-4" onSubmit={(e) => { e.preventDefault(); guard(async () => { const r = await call<{ authorize?: string }>("POST", "/api/connectors", { repo, name: cn.name, url: cn.url, token: cn.oauth ? undefined : cn.token, oauth: cn.oauth || undefined, client_id: cn.id || undefined, client_secret: cn.secret || undefined, acknowledged: cn.ok });
              if (r?.authorize) { window.location.href = r.authorize; return; } setCn({ name: "", url: "", token: "", ok: false, oauth: false, id: "", secret: "" }); setAdding(false); }); }}>
            <input className={field} aria-label="Connector name" placeholder="Name, e.g. Linear" value={cn.name} onChange={(e) => setCn({ ...cn, name: e.target.value })} />
            <input className={field} aria-label="Connector address" placeholder="https://example.com/mcp" value={cn.url} onChange={(e) => setCn({ ...cn, url: e.target.value })} />
            <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={cn.oauth} onChange={(e) => setCn({ ...cn, oauth: e.target.checked })} />Sign in with OAuth instead of a token</label>
            {cn.oauth ? <>
              <input className={field} aria-label="OAuth client ID" placeholder="Client ID (only if the server cannot register one itself)" value={cn.id} onChange={(e) => setCn({ ...cn, id: e.target.value })} />
              {cn.id && <input className={field} type="password" autoComplete="off" aria-label="OAuth client secret" placeholder="Client secret (if it has one)" value={cn.secret} onChange={(e) => setCn({ ...cn, secret: e.target.value })} />}</> :
              <input className={field} type="password" autoComplete="off" aria-label="Connector token" placeholder="Bearer token" value={cn.token} onChange={(e) => setCn({ ...cn, token: e.target.value })} />}
            <label className="flex items-start gap-2 text-sm"><input type="checkbox" className="mt-1" checked={cn.ok} onChange={(e) => setCn({ ...cn, ok: e.target.checked })} />
              <span>I understand that every Teammate's Tasks on this repository will act with my login on this service, each call after the Task creator approves it.</span></label>
            <div className="flex gap-3"><Button primary disabled={!cn.ok}>{cn.oauth ? "Continue to sign in" : "Connect"}</Button><button type="button" className="text-sm text-dim underline" onClick={() => setAdding(false)}>Cancel</button></div></form>}
        {conns.owner && <label className="mt-3 flex items-center gap-2 text-sm"><input type="checkbox" checked={conns.allow_private} onChange={(e) => guard(() => call("POST", "/api/connectors/private", { allow: e.target.checked }))} />
          Allow addresses on this computer or on private and Tailscale networks</label>}
      </section>
  );
}

// The sidebar's way in: say which repository, then see and add its Connectors.
export function ConnectorsPage({ repos }: { repos: string[] }) {
  const [typed, setTyped] = useState(""), [repo, setRepo] = useState("");
  // the Tasks arrive after the page does, so look again when they do
  useEffect(() => { const last = localStorage.getItem("repo") || repos[0]; if (!repo && !typed && last) { setTyped(last); setRepo(last); } }, [repos.length]);
  return (
    <Page title="Connectors">
      <p className="-mt-5 mb-6 text-dim">Connect MCP servers so the agent can use outside services. Each Connector belongs to one repository.</p>
      <form className="mb-8 flex flex-wrap gap-3" onSubmit={(e) => { e.preventDefault(); setRepo(typed.trim()); }}>
        <input className={`${field} w-72`} aria-label="Repository" placeholder="owner/name" list="connector-repos" value={typed} onChange={(e) => setTyped(e.target.value)} required />
        <datalist id="connector-repos">{repos.map((r) => <option key={r} value={r} />)}</datalist>
        <Button primary>Show</Button>
      </form>
      {repo && <Connectors key={repo} repo={repo} />}
    </Page>
  );
}
