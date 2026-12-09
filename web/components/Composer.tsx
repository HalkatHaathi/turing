"use client";
import { useEffect, useState } from "react";
import { ArrowUp, Eye, X } from "lucide-react";
import { call, Provider } from "@/lib/api";
import { Problem } from "./bits";

// The big rounded box on the home and Ask pages: a request, the repository, the model, and a send button.
export default function Composer({ ask, heading, placeholder }: { ask?: boolean; heading: string; placeholder: string }) {
  const [providers, setProviders] = useState<Provider[] | null>(null);
  const [repo, setRepo] = useState(""), [request, setRequest] = useState(""), [provider, setProvider] = useState("");
  const [review, setReview] = useState(false), [error, setError] = useState(""), [busy, setBusy] = useState(false);
  const [attach, setAttach] = useState<string[]>([]), [extra, setExtra] = useState("");
  const [items, setItems] = useState<{ name: string; text: string }[]>([]);
  // files are read here and sent as text: the server only gets the name as a label
  const pickFiles = async (files: FileList | null) => { if (files) setItems([...items, ...await Promise.all(Array.from(files).map(async (f) => ({ name: f.name, text: await f.text() })))]); };
  const owner = repo.split("/")[0];
  const addExtra = () => {
    const name = extra.trim().replace(/^.*\//, "");
    if (extra.includes("/") && extra.split("/")[0] !== owner) return setError(`Attached repositories must belong to ${owner}.`);
    setError(""); if (name && !attach.includes(name) && name !== repo.split("/")[1]) setAttach([...attach, name]); setExtra("");
  };

  useEffect(() => {
    setRepo(localStorage.getItem("repo") ?? "");
    call<Provider[]>("GET", "/api/providers").then((p) => { setProviders(p); setProvider(p[0]?.name ?? ""); }).catch((e) => setError(e.message));
  }, []);

  const send = async () => {
    setBusy(true); setError(""); localStorage.setItem("repo", repo);
    try { const { id } = await call<{ id: string }>("POST", "/api/tasks", { repo, request, provider, review: ask ? false : review, ask: !!ask, attach, items }); location.hash = `/tasks/${id}`; }
    catch (e) { setError((e as Error).message); setBusy(false); }
  };
  const pill = "h-8 rounded-md bg-raised px-3 text-[13px] text-dim outline-none hover:text-ink focus-visible:ring-2 focus-visible:ring-ink";

  return (
    <form onSubmit={(e) => { e.preventDefault(); send(); }} className="w-full">
      <h1 className="mb-6 text-center text-2xl font-semibold">{heading}</h1>
      <div className="rounded-xl bg-surface p-3 ring-1 ring-line focus-within:ring-dim">
        <textarea aria-label="Request" value={request} onChange={(e) => setRequest(e.target.value)} placeholder={placeholder} rows={3} required
          onKeyDown={(e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) e.currentTarget.form?.requestSubmit(); }}
          className="block w-full resize-none bg-transparent px-2 py-1.5 text-[15px] text-ink outline-none placeholder:text-faint" />
        <div className="mt-2 flex flex-wrap items-center gap-2">
          <input aria-label="Repository" value={repo} onChange={(e) => setRepo(e.target.value)} placeholder="owner/name" required autoComplete="off" className={`${pill} w-40 placeholder:text-faint`} />
          {providers && providers.length > 0 && (
            <select aria-label="Model" value={provider} onChange={(e) => setProvider(e.target.value)} className={`${pill} max-w-44`}>
              {providers.map((p) => <option key={p.name} value={p.name}>{p.name} · {p.model}</option>)}
            </select>)}
          {!ask && <button type="button" aria-pressed={review} onClick={() => setReview(!review)} title="See each edit as it happens and reject what you do not want"
            className={`${pill} inline-flex items-center gap-1.5 ${review ? "!bg-line !text-ink" : ""}`}><Eye size={13} aria-hidden />Review edits</button>}
          <input aria-label="Attach repository" value={extra} onChange={(e) => setExtra(e.target.value)} placeholder="attach repo"
            onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); addExtra(); } }} onBlur={() => extra && addExtra()}
            className={`${pill} w-28 placeholder:text-faint`} />
          {attach.map((a) => (
            <span key={a} className="inline-flex h-8 items-center gap-1 rounded-full bg-line pl-3 pr-1 text-[13px] text-ink">{a}
              <button type="button" aria-label={`Detach ${a}`} onClick={() => setAttach(attach.filter((x) => x !== a))} className="grid size-6 place-items-center rounded-full text-dim hover:text-ink"><X size={12} /></button></span>))}
          <label className={`${pill} inline-flex cursor-pointer items-center`} title="Files only this Task will see. Files named .env or holding private keys are refused; secrets inside ordinary files are not detected.">
            <input type="file" multiple aria-label="Add files for this Task" className="sr-only" onChange={(e) => { pickFiles(e.target.files); e.target.value = ""; }} />Add files</label>
          {items.map((i, n) => (
            <span key={n} className="inline-flex h-8 items-center gap-1 rounded-full bg-line pl-3 pr-1 text-[13px] text-ink">{i.name}
              <button type="button" aria-label={`Remove ${i.name}`} onClick={() => setItems(items.filter((_, k) => k !== n))} className="grid size-6 place-items-center rounded-full text-dim hover:text-ink"><X size={12} /></button></span>))}
          <button aria-label={ask ? "Ask" : "Start Task"} disabled={busy || !provider || !repo.trim() || !request.trim()}
            className="ml-auto grid size-8 place-items-center rounded-full bg-accent text-side hover:brightness-110 disabled:opacity-30"><ArrowUp size={16} /></button>
        </div>
      </div>
      <div className="mt-3 min-h-5 text-center">
        {providers && providers.length === 0 ? <a href="#/settings" className="text-dim underline underline-offset-4 hover:text-ink">Add a model provider first</a> : <Problem text={error} />}
      </div>
    </form>
  );
}
