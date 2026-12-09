"use client";
import { useEffect, useState } from "react";
import { Trash2 } from "lucide-react";
import { call, compact, Provider } from "@/lib/api";
import { Button, Problem, field } from "./bits";

export default function Settings() {
  const [mine, setMine] = useState<Provider[] | null>(null);
  const [form, setForm] = useState({ name: "", format: "anthropic", model: "", key: "", base_url: "", window: "", compact_at: "" });
  const [patterns, setPatterns] = useState<string | null>(null);
  const [error, setError] = useState(""), [saved, setSaved] = useState("");
  const set = (k: string) => (e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>) => setForm({ ...form, [k]: e.target.value });

  const load = () => call<Provider[]>("GET", "/api/providers").then(setMine).catch((e) => setError(e.message));
  useEffect(() => { load(); call<string[]>("GET", "/api/risky").then((p) => setPatterns(p.join("\n"))).catch((e) => setError(e.message)); }, []);

  const save = async (e: React.FormEvent) => {
    e.preventDefault(); setError("");
    // left empty, the server picks: the window from the model's name, compaction at half of it
    const number = (v: string) => v.trim() ? Number(v) : undefined;
    try { await call("POST", "/api/providers", { ...form, window: number(form.window), compact_at: number(form.compact_at) }); setForm({ ...form, key: "" }); await load(); } catch (x) { setError((x as Error).message); }
  };
  const remove = async (name: string) => { await call("POST", `/api/providers/${encodeURIComponent(name)}/remove`, {}); await load(); };
  const saveRisky = async () => {
    try { await call("POST", "/api/risky", { patterns: (patterns ?? "").split("\n").filter((l) => l.trim()) }); setSaved("Saved"); }
    catch (x) { setSaved((x as Error).message); }
  };

  return (
    <div className="mx-auto h-full max-w-2xl overflow-y-auto px-5 py-10">
      <h1 className="mb-8 text-xl font-semibold">Settings</h1>

      <section className="mb-12" aria-labelledby="providers">
        <h2 id="providers" className="mb-1 text-base font-semibold">Model providers</h2>
        <p className="mb-4 text-dim">Keys are encrypted on the server and only you can use them.</p>
        <ul className="mb-5 divide-y divide-line rounded-xl bg-surface">
          {mine === null ? <li className="px-4 py-3 text-faint">Loading…</li> : mine.length === 0
            ? <li className="px-4 py-3 text-faint">No providers yet. Add one below.</li>
            : mine.map((p) => (
              <li key={p.name} className="flex items-center justify-between gap-3 px-4 py-3">
                <span><span className="font-medium">{p.name}</span> <span className="text-dim">{p.format} · {p.model} · {compact(p.window)} context, compacts at {p.compact_at}%</span></span>
                <button aria-label={`Remove ${p.name}`} onClick={() => remove(p.name)} className="rounded-lg p-2 text-dim hover:text-bad"><Trash2 size={16} /></button>
              </li>))}
        </ul>
        <form onSubmit={save} className="grid gap-3 sm:grid-cols-2">
          <input className={field} placeholder="Name" aria-label="Name" value={form.name} onChange={set("name")} required />
          <select className={field} aria-label="Format" value={form.format} onChange={set("format")}>
            <option value="anthropic">Anthropic</option><option value="openai">OpenAI-compatible</option>
          </select>
          <input className={field} placeholder="Model" aria-label="Model" value={form.model} onChange={set("model")} required />
          <input className={field} type="password" placeholder="API key" aria-label="API key" autoComplete="off" value={form.key} onChange={set("key")} required />
          <input className={`${field} sm:col-span-2`} placeholder="Base URL (optional)" aria-label="Base URL" value={form.base_url} onChange={set("base_url")} />
          <input className={field} type="number" min={8000} max={10000000} placeholder="Context window in tokens (optional)" aria-label="Context window in tokens" value={form.window} onChange={set("window")} />
          <input className={field} type="number" min={10} max={50} placeholder="Compact at % (default 50)" aria-label="Compact at percent of the window" value={form.compact_at} onChange={set("compact_at")} />
          <div className="sm:col-span-2"><Button primary>Save provider</Button></div>
          <div className="sm:col-span-2"><Problem text={error} /></div>
        </form>
      </section>

      <section aria-labelledby="risky">
        <h2 id="risky" className="mb-1 text-base font-semibold">Risky commands</h2>
        <p className="mb-4 text-dim">One regular expression per line. A matching command waits for your approval. This catches mistakes; it is not a security boundary.</p>
        <textarea className={`${field} min-h-48 font-mono text-[13px]`} aria-label="Risky command patterns" value={patterns ?? ""} onChange={(e) => { setPatterns(e.target.value); setSaved(""); }} />
        <div className="mt-3 flex items-center gap-3"><Button primary onClick={saveRisky} disabled={patterns === null}>Save list</Button><span className="text-dim">{saved}</span></div>
      </section>
    </div>
  );
}
