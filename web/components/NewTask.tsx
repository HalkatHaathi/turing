"use client";
import { useEffect, useState } from "react";
import { ArrowUp } from "lucide-react";
import { call, Provider } from "@/lib/api";
import { Problem, field } from "./bits";

export default function NewTask() {
  const [providers, setProviders] = useState<Provider[] | null>(null);
  const [repo, setRepo] = useState(""), [request, setRequest] = useState(""), [provider, setProvider] = useState("");
  const [review, setReview] = useState(false);
  const [error, setError] = useState(""), [busy, setBusy] = useState(false);

  useEffect(() => {
    call<Provider[]>("GET", "/api/providers").then((p) => { setProviders(p); setProvider(p[0]?.name ?? ""); }).catch((e) => setError(e.message));
  }, []);

  const start = async () => {
    setBusy(true); setError("");
    try { const { id } = await call<{ id: string }>("POST", "/api/tasks", { repo, request, provider, review }); location.hash = `/tasks/${id}`; }
    catch (e) { setError((e as Error).message); setBusy(false); }
  };

  return (
    <div className="mx-auto flex h-full max-w-2xl flex-col justify-center gap-6 px-5 py-10">
      <h1 className="text-xl font-semibold">What should the agent work on?</h1>
      <form onSubmit={(e) => { e.preventDefault(); start(); }} className="flex flex-col gap-3">
        <label className="flex flex-col gap-1.5 text-dim">Repository
          <input className={field} value={repo} onChange={(e) => setRepo(e.target.value)} placeholder="owner/name" autoComplete="off" required />
        </label>
        <label className="flex flex-col gap-1.5 text-dim">Task
          <textarea className={`${field} min-h-32 resize-y`} value={request} onChange={(e) => setRequest(e.target.value)}
            placeholder="Describe the change. The agent works in its own sandbox and opens a pull request." required />
        </label>
        <div className="flex items-center justify-between gap-3">
          {providers && providers.length > 0 ? (
            <label className="flex items-center gap-2 text-dim">Model
              <select className="h-9 rounded-full bg-raised px-3 text-ink" value={provider} onChange={(e) => setProvider(e.target.value)}>
                {providers.map((p) => <option key={p.name} value={p.name}>{p.name} · {p.model}</option>)}
              </select>
            </label>
          ) : <a href="#/settings" className="text-dim underline underline-offset-4 hover:text-ink">{providers ? "Add a model provider first" : ""}</a>}
          <button disabled={busy || !provider} className="inline-flex h-9 items-center gap-2 rounded-full bg-ink px-4 text-sm font-medium text-ground hover:bg-white disabled:opacity-40">
            Start task <ArrowUp size={16} aria-hidden />
          </button>
        </div>
        <label className="flex items-center gap-2 text-dim">
          <input type="checkbox" checked={review} onChange={(e) => setReview(e.target.checked)} className="size-4 accent-white" />
          Review mode: see each edit as it happens and reject what you do not want
        </label>
        <Problem text={error} />
      </form>
    </div>
  );
}
