"use client";
import { useEffect, useState } from "react";
import { Trash2 } from "lucide-react";
import { call, Automation, Provider } from "@/lib/api";
import { Button, field, Page, Problem } from "./bits";

const FEATURED = [
  { name: "Weekly dependency check", every: "week", request: "Look for outdated or vulnerable dependencies and update the ones that are safe to update. Run the tests." },
  { name: "Daily flaky test hunt", every: "day", request: "Run the test suite a few times, find tests that fail intermittently, and fix the cause of one." },
  { name: "Hourly TODO sweep", every: "hour", request: "Find a TODO comment that is small and well defined, and resolve it." },
];
const every = (m: number) => m === 60 ? "Every hour" : m === 1440 ? "Every day" : m === 10080 ? "Every week" : `Every ${m} minutes`;

export default function Automations() {
  const [list, setList] = useState<Automation[] | null>(null), [providers, setProviders] = useState<Provider[]>([]);
  const [form, setForm] = useState({ name: "", repo: "", request: "", every: "day", provider: "", attach: "" });
  const [error, setError] = useState("");
  const set = (k: string) => (e: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement>) => setForm({ ...form, [k]: e.target.value });
  useEffect(() => {
    call<Automation[]>("GET", "/api/automations").then(setList).catch((e) => setError(e.message));
    call<Provider[]>("GET", "/api/providers").then((p) => { setProviders(p); setForm((f) => ({ ...f, provider: p[0]?.name ?? "", repo: localStorage.getItem("repo") ?? "" })); }).catch(() => {});
  }, []);
  const create = async (e: React.FormEvent) => {
    e.preventDefault(); setError("");
    try { await call("POST", "/api/automations", { ...form, attach: form.attach.split(/[\s,]+/).filter(Boolean) }); setList(await call<Automation[]>("GET", "/api/automations")); setForm({ ...form, name: "", request: "" }); }
    catch (x) { setError((x as Error).message); }
  };
  const remove = async (id: string) => setList(await call<Automation[]>("POST", `/api/automations/${id}/remove`, {}));

  return (
    <Page title="Automations">
      <p className="-mt-5 mb-8 text-dim">A schedule starts a session on its own, every hour, day or week, as you. Schedules run while the server is up.</p>
      <section aria-labelledby="mine" className="mb-10">
        <h2 id="mine" className="mb-2 text-xs text-faint">Your automations</h2>
        <ul className="divide-y divide-line rounded-2xl bg-surface">
          {list === null ? <li className="px-4 py-3 text-faint">Loading…</li> : list.length === 0 ? <li className="px-4 py-4 text-dim">None yet. Pick one below or write your own.</li>
            : list.map((a) => (
              <li key={a.id} className="flex items-center gap-4 px-4 py-3">
                <span className="min-w-0 flex-1"><span className="block truncate font-medium">{a.name}</span><span className="block truncate text-xs text-faint">{every(a.every_minutes)} · {a.repo}{a.attach.length ? ` + ${a.attach.length} attached` : ""}</span></span>
                <button aria-label={`Remove ${a.name}`} onClick={() => remove(a.id)} className="rounded-lg p-2 text-dim hover:text-bad"><Trash2 size={16} /></button>
              </li>))}
        </ul>
      </section>
      <section aria-labelledby="featured" className="mb-10">
        <h2 id="featured" className="mb-2 text-xs text-faint">Featured</h2>
        <ul className="grid gap-2 sm:grid-cols-3">{FEATURED.map((f) => (
          <li key={f.name}><button onClick={() => setForm({ ...form, ...f })} className="h-full w-full rounded-2xl bg-surface p-4 text-left hover:bg-raised">
            <span className="block font-medium">{f.name}</span><span className="mt-1 block text-xs text-faint">{every(f.every === "hour" ? 60 : f.every === "day" ? 1440 : 10080)}</span></button></li>))}</ul>
      </section>
      <section aria-labelledby="new">
        <h2 id="new" className="mb-2 text-xs text-faint">Create automation</h2>
        <form onSubmit={create} className="grid gap-3 sm:grid-cols-2">
          <input className={field} aria-label="Name" placeholder="Name" value={form.name} onChange={set("name")} required />
          <input className={field} aria-label="Repository" placeholder="owner/name" value={form.repo} onChange={set("repo")} required />
          <input className={`${field} sm:col-span-2`} aria-label="Attached repositories" placeholder="Attached repositories (names, optional)" value={form.attach} onChange={set("attach")} />
          <textarea className={`${field} min-h-24 resize-y sm:col-span-2`} aria-label="Request" placeholder="What should each session do?" value={form.request} onChange={set("request")} required />
          <select className={field} aria-label="How often" value={form.every} onChange={set("every")}><option value="hour">Every hour</option><option value="day">Every day</option><option value="week">Every week</option></select>
          <select className={field} aria-label="Model" value={form.provider} onChange={set("provider")}>{providers.map((p) => <option key={p.name} value={p.name}>{p.name} · {p.model}</option>)}</select>
          <div className="sm:col-span-2"><Button primary disabled={!form.provider}>Create automation</Button></div>
          <div className="sm:col-span-2"><Problem text={error} /></div>
        </form>
      </section>
    </Page>
  );
}
