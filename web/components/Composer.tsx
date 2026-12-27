"use client";
import { useEffect, useState } from "react";
import { ArrowUp, Plus, X } from "lucide-react";
import { call, Provider, readFile, Track } from "@/lib/api";
import { Problem } from "./bits";

// The rounded box on the home and Ask pages, with the repository and model on a quiet line under it.
// Inside a Project the repositories offered are the Project's own.
export default function Composer({ ask, heading, placeholder, project }: { ask?: boolean; heading: string; placeholder: string; project?: { id: string; repos: string[]; tracks: Track[]; tasks: { id: string; repo: string; track: string; name: string }[] } }) {
  const [providers, setProviders] = useState<Provider[] | null>(null);
  const [repo, setRepo] = useState(""), [request, setRequest] = useState(""), [provider, setProvider] = useState("");
  const [review, setReview] = useState(false), [error, setError] = useState(""), [busy, setBusy] = useState(false);
  const [attach, setAttach] = useState<string[]>([]), [extra, setExtra] = useState(""), [branch, setBranch] = useState("");
  const [track, setTrack] = useState(""); // "" starts a new one
  const [direct, setDirect] = useState(false); // commit onto the chosen branch instead of asking to merge into it
  const [items, setItems] = useState<{ name: string; text?: string; data?: string }[]>([]);
  // what GitHub offers to pick from; null until known, and the person types instead where it cannot be asked
  const [repos, setRepos] = useState<string[] | null>(null);
  const [branches, setBranches] = useState<{ default: string; branches: string[] } | null>(null);
  const own = project?.repos.join();
  useEffect(() => {
    if (project) return setRepos(project.repos);
    call<string[]>("GET", "/api/repos").then((r) => setRepos(r.length ? r : null)).catch(() => {});
  }, [own]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    setBranch(""); setDirect(false); setBranches(null);
    if (ask || !/^[\w.-]+\/[\w.-]+$/.test(repo)) return;
    let current = true; // a slower answer for the repository picked before is ignored
    const timer = setTimeout(() => call<{ default: string; branches: string[] }>("GET", `/api/branches?repo=${encodeURIComponent(repo)}`)
      .then((b) => { if (current) setBranches(b); }).catch(() => {}), repos ? 0 : 600);
    return () => { current = false; clearTimeout(timer); };
  }, [repo, ask, repos]);
  const pickRepo = (name: string) => { setRepo(name); setAttach([]); };
  // files are read here and sent as text: the server only gets the name as a label
  const pickFiles = async (files: FileList | null) => { if (files) setItems([...items, ...await Promise.all(Array.from(files).map(readFile))]); };
  const owner = repo.split("/")[0];
  const tracks = project?.tracks.filter((t) => t.repo === repo) ?? [];
  const earlier = project?.tasks.filter((t) => t.repo === repo) ?? [];
  // the choice is "" (a new Track), a Track's id, or "needs:" and a Task's id
  const needed = earlier.find((t) => `needs:${t.id}` === track);
  const joined = needed?.track ?? (tracks.some((t) => t.id === track) ? track : "");
  const addExtra = () => {
    const name = extra.trim().replace(/^.*\//, "");
    if (extra.includes("/") && extra.split("/")[0] !== owner) return setError(`Attached repositories must belong to ${owner}.`);
    setError(""); if (name && !attach.includes(name) && name !== repo.split("/")[1]) setAttach([...attach, name]); setExtra("");
  };

  useEffect(() => {
    setRepo(project ? project.repos[0] : localStorage.getItem("repo") ?? "");
    call<Provider[]>("GET", "/api/providers").then((p) => { setProviders(p); setProvider(p[0]?.name ?? ""); }).catch((e) => setError(e.message));
  }, []);

  const send = async () => {
    setBusy(true); setError(""); localStorage.setItem("repo", repo);
    try { const { id } = await call<{ id: string }>("POST", "/api/tasks", { repo, request, provider, review: ask ? false : review, ask: !!ask, attach, items, from_branch: ask || joined ? "" : branch.trim(), direct: !ask && !project && direct && !!branch.trim(), project: project?.id, track: joined || null, needs: needed ? [needed.id] : [] }); location.hash = `/tasks/${id}`; }
    catch (e) { setError((e as Error).message); setBusy(false); }
  };
  const quiet = "h-7 rounded-md bg-transparent px-1.5 text-[13px] outline-none hover:bg-raised focus-visible:ring-1 focus-visible:ring-line";
  const pick = `${quiet} max-w-56 appearance-none field-sizing-content text-ink disabled:opacity-40`;
  const chip = "inline-flex h-7 items-center gap-1 rounded-full bg-raised pl-3 pr-1 text-[13px] text-ink";

  return (
    <form onSubmit={(e) => { e.preventDefault(); send(); }} className="w-full">
      <h1 className="mb-6 text-center text-2xl font-semibold">{heading}</h1>
      <div className="flex items-end gap-2 rounded-3xl bg-surface p-2.5 ring-1 ring-line">
        <label className="grid size-9 shrink-0 cursor-pointer place-items-center rounded-full text-dim hover:bg-raised hover:text-ink focus-within:ring-1 focus-within:ring-line" title="Add files only this Task will see. Files named .env or holding private keys are refused; secrets inside ordinary files are not detected.">
          <input type="file" multiple aria-label="Add files for this Task" className="sr-only" onChange={(e) => { pickFiles(e.target.files); e.target.value = ""; }} /><Plus size={19} aria-hidden /></label>
        <textarea aria-label="Request" value={request} onChange={(e) => setRequest(e.target.value)} placeholder={placeholder} rows={1} required
          onKeyDown={(e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) e.currentTarget.form?.requestSubmit(); }}
          className="block max-h-60 min-w-0 flex-1 resize-none field-sizing-content bg-transparent py-1.5 text-[15px] text-ink outline-none placeholder:text-faint" />
        <button aria-label={ask ? "Ask" : "Start Task"} disabled={busy || !provider || !repo.trim() || (!!repos && !repos.includes(repo)) || !request.trim()}
          className="grid size-9 shrink-0 place-items-center rounded-full bg-accent text-side hover:brightness-110 disabled:opacity-30"><ArrowUp size={17} /></button>
      </div>
      <div className="mt-2 flex flex-wrap items-center gap-1 px-2 text-dim">
        {repos ? (
          <select aria-label="Repository" value={repos.includes(repo) ? repo : ""} onChange={(e) => pickRepo(e.target.value)} required className={pick}>
            <option value="" disabled>Choose a repository</option>
            {repos.map((r) => <option key={r} value={r}>{r}</option>)}
          </select>
        ) : <input aria-label="Repository" value={repo} onChange={(e) => setRepo(e.target.value)} placeholder="owner/name" required autoComplete="off" className={`${quiet} w-44 text-ink placeholder:text-faint`} />}
        {repos ? (
          <select aria-label="Attach repository" value="" onChange={(e) => setAttach([...attach, e.target.value])} className={pick}
            disabled={attach.length >= 4 || !repos.includes(repo)}>
            <option value="" disabled>+ repo</option>
            {repos.filter((r) => r !== repo && r.split("/")[0] === owner && !attach.includes(r.split("/")[1]))
              .map((r) => <option key={r} value={r.split("/")[1]}>{r.split("/")[1]}</option>)}
          </select>
        ) : <input aria-label="Attach repository" value={extra} onChange={(e) => setExtra(e.target.value)} placeholder="+ repo"
          onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); addExtra(); } }} onBlur={() => extra && addExtra()}
          className={`${quiet} w-20 placeholder:text-faint`} />}
        {tracks.length > 0 && (
          <select aria-label="Track" value={needed ? track : joined} onChange={(e) => setTrack(e.target.value)} className={pick}
            title="Tasks in one Track share a branch and a pull request, and run one at a time">
            <option value="">new Track</option>
            <optgroup label="Join a Track">{tracks.map((t) => <option key={t.id} value={t.id}>join: {t.name}</option>)}</optgroup>
            <optgroup label="Wait for a Task to succeed">{earlier.map((t) => <option key={t.id} value={`needs:${t.id}`}>needs: {t.name}</option>)}</optgroup>
          </select>)}
        {!ask && !joined && (branches ? (
          <select aria-label="Start from branch" value={branch} onChange={(e) => setBranch(e.target.value)} className={pick}
            title="The branch to start from; the pull request asks to merge into it">
            <option value="">from {branches.default}</option>
            {branches.branches.map((b) => <option key={b} value={b}>from {b}</option>)}
          </select>
        ) : <input aria-label="Start from branch" value={branch} onChange={(e) => setBranch(e.target.value)} placeholder="from branch" autoComplete="off"
          title="Start from this pushed branch instead of the default one; the pull request asks to merge into it" className={`${quiet} w-32 text-ink placeholder:text-faint`} />)}
        {!ask && !project && branch.trim() && (
          <select aria-label="Where the work goes" value={direct ? "direct" : "pr"} onChange={(e) => setDirect(e.target.value === "direct")} className={pick}
            title="A pull request leaves the branch untouched until you merge; committing puts the agent's work straight onto it">
            <option value="pr">as a pull request</option>
            <option value="direct">commit to the branch</option>
          </select>)}
        <span className="flex-1" />
        {providers && providers.length > 0 && (
          <select aria-label="Model" value={provider} onChange={(e) => setProvider(e.target.value)} title={providers.find((p) => p.name === provider)?.model}
            className={`${quiet} max-w-44 appearance-none field-sizing-content text-ink`}>
            {providers.map((p) => <option key={p.name} value={p.name}>{p.name}</option>)}
          </select>)}
        {!ask && <button type="button" aria-pressed={review} onClick={() => setReview(!review)} title={review ? "You see each edit as it happens and can reject it" : "Edits are made without asking. Click to review each one"}
          className={quiet}>{review ? "Review" : "Auto"}</button>}
      </div>
      {(attach.length > 0 || items.length > 0) && (
        <div className="mt-2 flex flex-wrap gap-2 px-2">
          {attach.map((a) => (
            <span key={a} className={chip}>{a}
              <button type="button" aria-label={`Detach ${a}`} onClick={() => setAttach(attach.filter((x) => x !== a))} className="grid size-6 place-items-center rounded-full text-dim hover:text-ink"><X size={12} /></button></span>))}
          {items.map((i, n) => (
            <span key={n} className={chip}>{i.name}
              <button type="button" aria-label={`Remove ${i.name}`} onClick={() => setItems(items.filter((_, k) => k !== n))} className="grid size-6 place-items-center rounded-full text-dim hover:text-ink"><X size={12} /></button></span>))}
        </div>)}
      <div className="mt-3 min-h-5 text-center">
        {error ? <Problem text={error} /> : providers && providers.length === 0 ? <a href="#/settings" className="text-dim underline underline-offset-4 hover:text-ink">Add a model provider first</a> : null}
      </div>
    </form>
  );
}
