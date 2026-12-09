"use client";
import { useEffect, useState } from "react";
import { call, ContextItem, Finding, readFile } from "@/lib/api";
import { Button, field, Page, Problem, ToneDot } from "./bits";

type Usage = { caps: Record<string, number>; usage: { items: number; bytes: number; host_bytes: number }; owner: boolean;
  rules: { skip_dirs: string[]; types: string[]; names: string[]; binary: string[] } };
type Conn = { id: number; name: string; url: string; added_by: string; status: string; reason: string | null; tools: string[]; can_remove: boolean };
type Conns = { connectors: Conn[]; allow_private: boolean; owner: boolean };
type Done = { added: number; replaced: number; unchanged: number; removed: number; skipped: { path: string; reason: string }[] };

const tone = (s: string) => s === "ready" ? "ok" : s === "failed" ? "bad" : "warn";
const mb = (n: number) => n >= 100_000 ? `${(n / 1e6).toFixed(1)} MB` : `${n.toLocaleString()} bytes`;
const LABELS: Record<string, string> = { file_bytes: "Bytes per file", folder_files: "Files per folder", folder_bytes: "Bytes per folder",
  repo_bytes: "Bytes per repository", repo_items: "Items per repository", task_bytes: "Bytes per Task", host_bytes: "Bytes on this Host" };

export default function Context({ repo }: { repo: string }) {
  const [title, setTitle] = useState(""), [text, setText] = useState(""), [name, setName] = useState(""), [data, setData] = useState("");
  const [replacing, setReplacing] = useState<ContextItem | null>(null);
  const [items, setItems] = useState<ContextItem[] | null>(null), [error, setError] = useState("");
  const [use, setUse] = useState<Usage | null>(null), [folder, setFolder] = useState(""), [picked, setPicked] = useState<File[]>([]);
  const [found, setFound] = useState<Finding[]>([]), [edits, setEdits] = useState<Record<number, string>>({}), [replaces, setReplaces] = useState<Record<number, string>>({});
  const [done, setDone] = useState<Done | null>(null), [local, setLocal] = useState<string[]>([]), [caps, setCaps] = useState<Record<string, string> | null>(null);
  const [conns, setConns] = useState<Conns | null>(null), [cn, setCn] = useState({ name: "", url: "", token: "", ok: false }), [adding, setAdding] = useState(false);
  const load = (n: string) => {
    if (!n) { setItems(null); setUse(null); setConns(null); return Promise.resolve(); }
    call<Conns>("GET", `/api/connectors?repo=${encodeURIComponent(n)}`).then(setConns).catch(() => setConns(null));
    call<Usage>("GET", `/api/context/usage?repo=${encodeURIComponent(n)}`).then((u) => setUse(u.caps ? u : null)).catch(() => {});
    call<Finding[]>("GET", `/api/findings?repo=${encodeURIComponent(n)}`).then(setFound).catch(() => {});
    return call<ContextItem[]>("GET", `/api/context?repo=${encodeURIComponent(n)}`).then(setItems).catch((e) => setError(e.message));
  };
  useEffect(() => { load(repo); }, [repo]);
  // indexing happens in the background: look again until nothing waits
  useEffect(() => {
    if (!items?.some((i) => i.state === "waiting" || i.state === "indexing")) return;
    const timer = setTimeout(() => load(repo), 1500);
    return () => clearTimeout(timer);
  }, [items]);
  const clear = () => { setTitle(""); setText(""); setName(""); setData(""); setReplacing(null); };
  const guard = async (what: () => Promise<unknown>) => { setError(""); try { await what(); await load(repo); } catch (x) { setError((x as Error).message); } };
  const send = (e: React.FormEvent) => { e.preventDefault(); guard(async () => {
    await call("POST", replacing ? `/api/context/${replacing.id}/replace` : "/api/context", { repo, title, text: data ? undefined : text, data: data || undefined, name: name || undefined }); clear(); }); };
  const remove = (i: ContextItem) => guard(() => call("POST", `/api/context/${i.id}/remove`, {}));
  // the file is read here and sent as text: the server never gets a path, and only the name as a label
  const pick = async (file?: File) => { if (!file) return; const r = await readFile(file); setText(r.text ?? ""); setData(r.data ?? ""); setName(file.name); if (!title) setTitle(file.name); };

  const choose = (files: FileList | null) => {
    const list = Array.from(files ?? []); setPicked(list); setDone(null);
    setFolder(list[0] ? (list[0] as File & { webkitRelativePath: string }).webkitRelativePath.split("/")[0] : "");
  };
  const upload = () => guard(async () => {
    if (!use) throw new Error("Give a repository first.");
    const skip = new Set(use.rules.skip_dirs), types = new Set(use.rules.types), names = new Set(use.rules.names);
    const sending: { path: string; text?: string; data?: string }[] = [], left: Record<string, number> = {};
    for (const f of picked) {
      const path = (f as File & { webkitRelativePath: string }).webkitRelativePath.split("/").slice(1).join("/");
      const dir = path.split("/").slice(0, -1).find((p) => skip.has(p));
      if (dir) { left[dir] = (left[dir] ?? 0) + 1; continue; }  // thousands of these: counted, not sent
      const leaf = path.split("/").pop() ?? "", dot = leaf.lastIndexOf(".");
      const readable = (dot > 0 && types.has(leaf.slice(dot).toLowerCase()) || names.has(leaf.toLowerCase())) && f.size <= use.caps.file_bytes;
      const binary = use.rules.binary.includes(leaf.slice(dot).toLowerCase());
      sending.push(!readable ? { path } : binary ? { path, data: (await readFile(f)).data } : { path, text: await f.text() });
    }
    setLocal(Object.entries(left).map(([d, n]) => `${n} files inside ${d}, a Git, dependency or build folder`));
    setDone(await call<Done>("POST", "/api/context/folder", { repo, folder, files: sending })); setPicked([]);
  });
  const folders = [...new Set((items ?? []).filter((i) => i.folder).map((i) => i.folder as string))];
  const meter = (label: string, used: number, cap: number, bytes = false) => (
    <li key={label} className="flex justify-between gap-4"><span>{label}</span><span className="text-faint">{bytes ? mb(used) : used.toLocaleString()} of {bytes ? mb(cap) : cap.toLocaleString()}</span></li>);
  return (
    <Page title={`Memory · ${repo}`}>
      <p className="-mt-5 mb-8 text-dim">What every Task on this repository can search: text, files and folders the team adds here. The agent sees the passages that best match each request.</p>
      <form onSubmit={send} className="mb-8 grid gap-3">
        {replacing && <p className="text-sm text-warn">Replacing “{replacing.title}”. The old version stays in use until the new one is indexed. <button type="button" className="underline" onClick={clear}>Cancel</button></p>}
        <input className={field} placeholder="Title (optional)" aria-label="Title" value={title} onChange={(e) => setTitle(e.target.value)} />
        <textarea className={`${field} min-h-40`} placeholder={data ? `${name} will be read when it is added` : "What the agent should know, or choose a text, Markdown, code, PDF or Word file below"} aria-label="Text" value={text} onChange={(e) => setText(e.target.value)} required={!data} />
        <input type="file" aria-label="Choose a file" className="text-sm text-dim" onChange={(e) => pick(e.target.files?.[0])} />
        <p className="text-xs text-faint">Files named .env, or holding private keys, are refused. Secrets inside an ordinary file are not detected: leave them out. Everyone on the team can see what you add.</p>
        <div><Button primary>{replacing ? "Replace" : "Add"}</Button></div>
      </form>
      <section aria-labelledby="folder" className="mb-8 grid gap-3">
        <h2 id="folder" className="text-sm font-semibold">Upload a folder</h2>
        <p className="text-sm text-dim">A static copy. Uploading a folder of the same name again replaces the whole copy. Git, dependency and build folders, unsupported types and secret files are left out, and listed.</p>
        <input type="file" aria-label="Choose a folder" className="text-sm text-dim" onChange={(e) => choose(e.target.files)}
          {...{ webkitdirectory: "", directory: "" } as Record<string, string>} />
        {picked.length > 0 && <div className="flex flex-wrap items-center gap-3">
          <input className={`${field} w-56`} aria-label="Folder name" value={folder} onChange={(e) => setFolder(e.target.value)} />
          <span className="text-sm text-dim">{picked.length} files chosen</span>
          <Button primary type="button" onClick={upload}>Upload folder</Button></div>}
        {done && <div className="text-sm text-dim" role="status">
          <p>Added {done.added}, replaced {done.replaced}, unchanged {done.unchanged}, removed {done.removed}. Skipped {done.skipped.length + local.length ? `${done.skipped.length + local.length} entries:` : "nothing."}</p>
          {(done.skipped.length > 0 || local.length > 0) && <ul className="mt-1 max-h-40 overflow-auto text-xs text-faint">
            {local.map((l) => <li key={l}>{l}</li>)}{done.skipped.map((s) => <li key={s.path}>{s.path}: {s.reason}</li>)}</ul>}</div>}
      </section>
      <Problem text={error} />
      {use && <section aria-labelledby="usage" className="mb-8">
        <h2 id="usage" className="mb-2 text-sm font-semibold">Storage</h2>
        <ul className="grid gap-1 rounded-2xl bg-surface px-4 py-3 text-sm">
          {meter("Items in this repository", use.usage.items, use.caps.repo_items)}
          {meter("Stored for this repository", use.usage.bytes, use.caps.repo_bytes, true)}
          {meter("Stored on this Host", use.usage.host_bytes, use.caps.host_bytes, true)}
          <li className="text-faint">Each file may be {mb(use.caps.file_bytes)}; a folder {use.caps.folder_files} files and {mb(use.caps.folder_bytes)}; a Task {mb(use.caps.task_bytes)}.</li>
        </ul>
        {use.owner && <div className="mt-2">{caps === null ? <button className="text-sm text-dim underline" onClick={() => setCaps(Object.fromEntries(Object.entries(use.caps).map(([k, v]) => [k, String(v)])))}>Change caps</button> :
          <form className="grid gap-2 rounded-2xl bg-surface p-4" onSubmit={(e) => { e.preventDefault(); guard(async () => { await call("POST", "/api/context/caps", { caps: Object.fromEntries(Object.entries(caps).map(([k, v]) => [k, Number(v)])) }); setCaps(null); }); }}>
            {Object.keys(LABELS).map((k) => <label key={k} className="flex items-center justify-between gap-4 text-sm">{LABELS[k]}<input className={`${field} w-44`} inputMode="numeric" value={caps[k] ?? ""} onChange={(e) => setCaps({ ...caps, [k]: e.target.value })} /></label>)}
            <div className="flex gap-3"><Button primary>Save caps</Button><button type="button" className="text-sm text-dim underline" onClick={() => setCaps(null)}>Cancel</button></div></form>}</div>}
      </section>}
      {found.some((f) => f.state === "offered" || f.state === "approved") && <section aria-labelledby="findings" className="mb-8">
        <h2 id="findings" className="mb-2 text-xs text-faint">Findings</h2>
        <p className="mb-2 text-sm text-dim">What agents learned. Later Tasks see a Finding only after the Task's creator or the Host owner approves it.</p>
        <ul className="divide-y divide-line rounded-2xl bg-surface">
          {found.filter((f) => f.state === "offered" || f.state === "approved").map((f) => (
            <li key={f.id} className="grid gap-2 px-4 py-3">
              {f.can_decide ? <textarea className={`${field} min-h-16`} aria-label={`Finding ${f.id}`} value={edits[f.id] ?? f.claim} onChange={(e) => setEdits({ ...edits, [f.id]: e.target.value })} />
                : <p className="font-medium">{f.claim}</p>}
              <p className="text-xs text-faint">{f.state} · {f.checked ? "checked by the Host" : "UNVERIFIED: rests on a document, a Connector result or a command the Host did not run"} · {
                f.evidence.type === "file" ? `file ${f.evidence.path}` : f.evidence.type === "command" ? `command ${f.evidence.command}` : `${f.evidence.type}: ${f.evidence.reference}`}</p>
              {f.can_decide && <div className="flex flex-wrap items-center gap-2">
                <select aria-label="Replaces" className={`${field} w-56`} value={replaces[f.id] ?? ""} onChange={(e) => setReplaces({ ...replaces, [f.id]: e.target.value })}>
                  <option value="">Replaces nothing</option>
                  {found.filter((o) => o.state === "approved").map((o) => <option key={o.id} value={o.id}>Replaces: {o.claim.slice(0, 40)}</option>)}</select>
                <Button primary type="button" onClick={() => guard(() => call("POST", `/api/findings/${f.id}/approve`, { claim: edits[f.id] ?? f.claim, replaces: replaces[f.id] ? Number(replaces[f.id]) : undefined }))}>Approve</Button>
                <Button type="button" onClick={() => guard(() => call("POST", `/api/findings/${f.id}/reject`, {}))}>Reject</Button></div>}
              {f.can_delete && <div><button className="rounded-lg px-2 py-1 text-sm text-dim hover:text-bad" onClick={() => guard(() => call("POST", `/api/findings/${f.id}/delete`, {}))}>Delete</button></div>}
            </li>))}
        </ul>
      </section>}
      {conns && <section aria-labelledby="connectors" className="mb-8">
        <h2 id="connectors" className="mb-2 text-sm font-semibold">Connectors</h2>
        <p className="mb-2 text-sm text-dim">Outside services (MCP servers) this repository's Tasks can use. Every call waits for the Task creator's approval.</p>
        <ul className="divide-y divide-line rounded-2xl bg-surface">
          {conns.connectors.length === 0 ? <li className="px-4 py-4 text-dim">None yet.</li> : conns.connectors.map((c) => (
            <li key={c.id} className="grid gap-1 px-4 py-3">
              <div className="flex items-center gap-3"><ToneDot tone={c.status === "connected" ? "ok" : c.status === "unreachable" ? "bad" : "warn"} />
                <span className="font-medium">{c.name}</span><span className="text-sm text-dim">{c.status === "needs reconnecting" ? `Needs reconnecting (${c.added_by})` : c.status}</span>
                <span className="flex-1" />
                <button className="text-sm text-dim underline" onClick={() => guard(() => call("POST", `/api/connectors/${c.id}/check`, {}))}>Check</button>
                {c.can_remove && <button className="text-sm text-dim hover:text-bad" onClick={() => guard(() => call("POST", `/api/connectors/${c.id}/remove`, {}))}>Remove</button>}</div>
              <p className="text-xs text-faint">{c.url} · connected by {c.added_by}{c.reason ? ` · ${c.reason}` : ""}</p>
              <p className="text-xs text-faint">Tools: {c.tools.length ? c.tools.join(", ") : "none"}</p>
            </li>))}
        </ul>
        {!adding ? <button className="mt-2 text-sm text-dim underline" onClick={() => setAdding(true)}>Add a Connector</button> :
          <form className="mt-2 grid gap-2 rounded-2xl bg-surface p-4" onSubmit={(e) => { e.preventDefault(); guard(async () => { await call("POST", "/api/connectors", { repo, name: cn.name, url: cn.url, token: cn.token, acknowledged: cn.ok }); setCn({ name: "", url: "", token: "", ok: false }); setAdding(false); }); }}>
            <input className={field} aria-label="Connector name" placeholder="Name, e.g. Linear" value={cn.name} onChange={(e) => setCn({ ...cn, name: e.target.value })} />
            <input className={field} aria-label="Connector address" placeholder="https://example.com/mcp" value={cn.url} onChange={(e) => setCn({ ...cn, url: e.target.value })} />
            <input className={field} type="password" autoComplete="off" aria-label="Connector token" placeholder="Bearer token" value={cn.token} onChange={(e) => setCn({ ...cn, token: e.target.value })} />
            <label className="flex items-start gap-2 text-sm"><input type="checkbox" className="mt-1" checked={cn.ok} onChange={(e) => setCn({ ...cn, ok: e.target.checked })} />
              <span>I understand that every Teammate's Tasks on this repository will act with my login on this service, each call after the Task creator approves it.</span></label>
            <div className="flex gap-3"><Button primary disabled={!cn.ok}>Connect</Button><button type="button" className="text-sm text-dim underline" onClick={() => setAdding(false)}>Cancel</button></div></form>}
        {conns.owner && <label className="mt-3 flex items-center gap-2 text-sm"><input type="checkbox" checked={conns.allow_private} onChange={(e) => guard(() => call("POST", "/api/connectors/private", { allow: e.target.checked }))} />
          Allow addresses on this computer or on private and Tailscale networks</label>}
      </section>}
      <section aria-labelledby="items">
        <h2 id="items" className="mb-2 text-sm font-semibold">Items</h2>
        <ul className="divide-y divide-line rounded-2xl bg-surface">
          {items === null ? <li className="px-4 py-3 text-faint">Give a repository to see its items.</li> : items.length === 0 ? <li className="px-4 py-4 text-dim">None yet.</li> : <>
            {folders.map((f) => { const own = items.filter((i) => i.folder === f), first = own[0], waiting = own.filter((i) => i.state !== "ready").length; return (
              <li key={`folder-${f}`} className="flex items-center gap-3 px-4 py-3">
                <ToneDot tone={own.some((i) => i.state === "failed") ? "bad" : waiting ? "warn" : "ok"} />
                <span className="min-w-0 flex-1"><span className="block truncate font-medium">{f}/</span>
                  <span className="block truncate text-xs text-faint">folder · {own.length} files{waiting ? `, ${waiting} not ready` : ""} · added by {first.added_by}</span></span>
                {first.can_change && <button className="rounded-lg px-2 py-1 text-sm text-dim hover:text-bad" onClick={() => guard(() => call("POST", "/api/context/folder/remove", { repo, folder: f }))}>Delete</button>}
              </li>); })}
            {items.filter((i) => !i.folder).map((i) => (
              <li key={i.id} className="flex items-center gap-3 px-4 py-3">
                <ToneDot tone={tone(i.state)} />
                <span className="min-w-0 flex-1"><span className="block truncate font-medium">{i.title}</span>
                  <span className="block truncate text-xs text-faint">{i.state}{i.reason ? `: ${i.reason}` : ""} · added by {i.added_by}</span></span>
                {i.can_change && <>
                  <button className="rounded-lg px-2 py-1 text-sm text-dim hover:text-ink" onClick={() => { setReplacing(i); setTitle(i.title); setText(""); setName(""); setData(""); }}>Replace</button>
                  <button className="rounded-lg px-2 py-1 text-sm text-dim hover:text-bad" onClick={() => remove(i)}>Delete</button></>}
              </li>))}</>}
        </ul>
      </section>
    </Page>
  );
}
