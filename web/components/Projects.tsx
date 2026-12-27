"use client";
import { useEffect, useRef, useState } from "react";
import { X } from "lucide-react";
import { call, line, title, Ev, Project, Provider, Task, Track } from "@/lib/api";
import { Button, Chip, field, Page, Problem, toneText } from "./bits";
import Composer from "./Composer";
import { Reply } from "./Steps";

type Shown = Project & { tasks: Task[]; usd?: number; unpriced?: number };

// The goal and repositories of a Project, for making one and for changing it.
function ProjectForm({ start, action, save }: { start?: Project; action: string; save: (goal: string, repos: string[]) => Promise<void> }) {
  const [goal, setGoal] = useState(start?.goal ?? ""), [repos, setRepos] = useState(start?.repos ?? []), [typed, setTyped] = useState("");
  const [known, setKnown] = useState<string[]>([]), [error, setError] = useState(""), [busy, setBusy] = useState(false);
  useEffect(() => { call<string[]>("GET", "/api/repos").then(setKnown).catch(() => {}); }, []);
  const add = (name: string) => { if (name.trim() && !repos.includes(name.trim())) setRepos([...repos, name.trim()]); setTyped(""); };
  const submit = async (e: React.FormEvent) => {
    e.preventDefault(); setError(""); setBusy(true);
    try { await save(goal, typed.trim() && !repos.includes(typed.trim()) ? [...repos, typed.trim()] : repos); setTyped(""); }
    catch (x) { setError((x as Error).message); }
    setBusy(false);
  };
  return (
    <form onSubmit={submit} className="flex flex-col gap-3">
      <textarea className={`${field} min-h-24 resize-y`} aria-label="Goal" placeholder="What is this Project for?" value={goal} onChange={(e) => setGoal(e.target.value)} required />
      {repos.length > 0 && <div className="flex flex-wrap gap-2">{repos.map((r) => (
        <Chip key={r}>{r}<button type="button" aria-label={`Remove ${r}`} onClick={() => setRepos(repos.filter((x) => x !== r))} className="hover:text-ink"><X size={12} /></button></Chip>))}</div>}
      <input className={field} aria-label="Add repository" list="project-repos" placeholder="Add a repository (owner/name), then press Enter" value={typed}
        onChange={(e) => known.includes(e.target.value) ? add(e.target.value) : setTyped(e.target.value)}
        onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); add(typed); } }} />
      <datalist id="project-repos">{known.filter((r) => !repos.includes(r)).map((r) => <option key={r} value={r} />)}</datalist>
      <div><Button primary disabled={busy || !goal.trim() || (!repos.length && !typed.trim())}>{action}</Button></div>
      <Problem text={error} />
    </form>
  );
}

export function NewProject() {
  return (
    <Page title="New project">
      <p className="-mt-5 mb-6 text-dim">A Project keeps the Tasks for one goal together.</p>
      <ProjectForm action="Create project" save={async (goal, repos) => { const { id } = await call<{ id: string }>("POST", "/api/projects", { goal, repos }); location.hash = `/projects/${id}`; }} />
    </Page>
  );
}

type Proposal = { id: string; brief: string; repo: string; track?: string; needs?: string[]; follow_up?: string; ready?: string };

// What the Coordinator proposes: the Owner edits, moves, starts or dismisses; nothing runs until then.
function Proposals({ id, items, tasks, tracks, provider, open, done }: { id: string; items: Proposal[]; tasks: Task[]; tracks: Track[]; provider: string; open: boolean; done: () => void }) {
  const [off, setOff] = useState<string[]>([]), [edits, setEdits] = useState<Record<string, { brief?: string; track?: string }>>({});
  const [error, setError] = useState(""), [busy, setBusy] = useState(false);
  const picked = items.filter((i) => !off.includes(i.id));
  const edit = (key: string, more: { brief?: string; track?: string }) => setEdits((e) => ({ ...e, [key]: { ...e[key], ...more } }));
  const called = (key: string) => { const t = tasks.find((x) => x.id === key); return t ? `"${title(t).slice(0, 40)}"` : key; };
  const send = async (approve: boolean) => {
    setError(""); setBusy(true);
    try { await call("POST", `/api/projects/${id}/decide`, { provider, decisions: picked.map((i) => ({ id: i.id, approve, ...edits[i.id] })) }); setOff([]); }
    catch (x) { setError((x as Error).message); }
    done(); setBusy(false);
  };
  // the Tracks an item can be moved to: those that exist, and those the other proposals name
  const named = (repo: string) => [...new Map([...tracks.filter((t) => t.repo === repo).map((t) => [t.id, t.name] as const),
    ...items.filter((i) => i.repo === repo && i.track && i.track !== i.id && !tracks.some((t) => t.id === i.track)).map((i) => [i.track!, /^p\d+$/.test(i.track!) ? `with ${i.track}` : `new: ${i.track}`] as const)])];
  return (
    <div className="mb-3 rounded-2xl bg-surface p-4">
      <p className="mb-3 font-medium">Proposed tasks</p>
      <ul className="flex flex-col gap-4">{items.map((i) => (
        <li key={i.id} className="flex gap-3">
          {open && <input type="checkbox" className="mt-2.5" aria-label={`Include ${i.id}`} checked={!off.includes(i.id)} onChange={(e) => setOff(e.target.checked ? off.filter((x) => x !== i.id) : [...off, i.id])} />}
          <div className="min-w-0 flex-1">
            {open ? <textarea aria-label={`Brief of ${i.id}`} className="w-full resize-none field-sizing-content rounded-lg bg-ground px-3 py-2 text-ink outline-none" value={edits[i.id]?.brief ?? i.brief} onChange={(e) => edit(i.id, { brief: e.target.value })} />
              : <p className="whitespace-pre-wrap">{i.brief}</p>}
            <p className="mt-1 flex flex-wrap items-center gap-2 text-xs text-faint">
              <span>{i.id} · {i.repo}</span>
              {i.ready ? <span>marks Track {tracks.find((t) => t.id === i.ready)?.name ?? i.ready} ready for review</span>
                : i.follow_up ? <span>follow-up to {called(i.follow_up)}</span> : open ? (
                <select aria-label={`Track of ${i.id}`} className="rounded bg-ground px-1.5 py-0.5 text-ink" value={edits[i.id]?.track ?? i.track} onChange={(e) => edit(i.id, { track: e.target.value })}>
                  {!named(i.repo).some(([key]) => key === i.track) && <option value={i.track}>new Track</option>}
                  {named(i.repo).map(([key, name]) => <option key={key} value={key}>Track {name}</option>)}
                  <option value="new">a Track of its own</option>
                </select>) : <span>Track {i.track}</span>}
              {!!i.needs?.length && <span>needs {i.needs.map(called).join(", ")}</span>}
            </p>
          </div>
        </li>))}</ul>
      {open && <div className="mt-4 flex gap-2">
        <Button primary disabled={busy || !picked.length || !provider} onClick={() => send(true)}>Start {picked.length}</Button>
        <Button disabled={busy || !picked.length} onClick={() => send(false)}>Dismiss {picked.length}</Button>
      </div>}
      <Problem text={error} />
    </div>
  );
}

// The conversation with the Coordinator: what was said, what it answered, and why a turn stopped short.
function Coordinator({ id, open, tasks, tracks }: { id: string; open: boolean; tasks: Task[]; tracks: Track[] }) {
  const [events, setEvents] = useState<Ev[]>([]), [text, setText] = useState(""), [error, setError] = useState(""), [busy, setBusy] = useState(false);
  const [providers, setProviders] = useState<Provider[]>([]), [provider, setProvider] = useState("");
  useEffect(() => { if (open) call<Provider[]>("GET", "/api/providers").then((p) => { setProviders(p); setProvider(p[0]?.name ?? ""); }).catch(() => {}); }, [open]);
  const again = useRef(() => {});
  useEffect(() => {
    let seen = 0, current = true, waiting = false;
    const load = async () => {
      if (waiting) return; // a slow answer must not be asked for twice, or its events would show twice
      waiting = true;
      try { const more = await call<Ev[]>("GET", `/api/projects/${id}/events?after=${seen}`); if (current && more.length) { seen += more.length; setEvents((e) => [...e, ...more]); } }
      catch { /* the next round asks again */ }
      waiting = false;
    };
    again.current = load; load(); const timer = setInterval(load, 2000);
    return () => { current = false; clearInterval(timer); };
  }, [id]);
  const called = (key: string) => { const t = tasks.find((x) => x.id === key); return t ? title(t).slice(0, 40) : key; };
  const said = events.flatMap((e, n) => e.type === "submitted" ? [{ n, you: true, text: String(e.request) }]
    : e.type === "followup" && e.news ? [{ n, you: false, note: true, text: (e.news as { task: string; status: string }[]).map((x) => `${called(x.task)}: ${x.status.replace(/_/g, " ")}`).join(", ") }]
    : e.type === "followup" || e.type === "message" ? [{ n, you: true, text: e.text! }]
    : e.type === "reply" && e.text ? [{ n, you: false, text: e.text }]
    : e.type === "finished" && e.status !== "answered" && e.reason ? [{ n, you: false, text: `${e.status}: ${e.reason}` }] : []);
  const settled = new Set(events.filter((e) => e.type === "decided").map((e) => e.item));
  const waiting = events.flatMap((e) => e.type === "proposal" ? (e.items as Proposal[]).filter((i) => !settled.has(i.id)) : []);
  const last = events.map((e) => e.type).reduce((at, type, n) => ["submitted", "followup", "continued"].includes(type) ? n : at, -1);
  const thinking = last >= 0 && !events.slice(last).some((e) => e.type === "finished");
  const send = async (e: React.FormEvent) => {
    e.preventDefault(); setError(""); setBusy(true);
    try { await call("POST", `/api/projects/${id}/say`, { text, provider }); setText(""); } catch (x) { setError((x as Error).message); }
    setBusy(false);
  };
  return (
    <section aria-labelledby="coordinator" className="mb-10">
      <h2 id="coordinator" className="mb-2 text-xs text-faint">Coordinator</h2>
      <div aria-live="polite" className="mb-3 flex flex-col gap-3">
        {said.length === 0 && <p className="text-dim">{open ? "Ask it about the code or the Tasks. It reads them; it changes and starts nothing." : "Nothing said yet."}</p>}
        {said.map((s) => "note" in s ? <p key={s.n} className="text-xs text-faint">{s.text}</p> : s.you ? <p key={s.n} className="self-end whitespace-pre-wrap rounded-2xl bg-raised px-4 py-2">{s.text}</p> : <Reply key={s.n} text={s.text} />)}
        {thinking && <p className="text-faint">Reading and thinking…</p>}
      </div>
      {waiting.length > 0 && <Proposals id={id} items={waiting} tasks={tasks} tracks={tracks} provider={provider} open={open} done={() => again.current()} />}
      {open && (
        <form onSubmit={send} className="flex flex-wrap items-end gap-2">
          <textarea className={`${field} min-w-0 flex-1 resize-none field-sizing-content`} rows={1} aria-label="Message to the Coordinator" placeholder="Talk to the Coordinator" value={text} onChange={(e) => setText(e.target.value)} required
            onKeyDown={(e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) e.currentTarget.form?.requestSubmit(); }} />
          {providers.length > 1 && <select aria-label="Coordinator's model" value={provider} onChange={(e) => setProvider(e.target.value)} className="h-10 rounded-lg bg-surface px-2 text-ink">
            {providers.map((p) => <option key={p.name} value={p.name}>{p.name}</option>)}</select>}
          <Button primary disabled={busy || !provider || !text.trim()}>Send</Button>
          <div className="w-full"><Problem text={error} /></div>
        </form>)}
    </section>
  );
}

export function ProjectPage({ id }: { id: string }) {
  const [project, setProject] = useState<Shown | null>(null), [editing, setEditing] = useState(false), [error, setError] = useState("");
  const load = () => call<Shown>("GET", `/api/projects/${id}`).then((p) => { setProject(p); setError(""); }).catch((e) => setError(e.message));
  useEffect(() => { load(); const timer = setInterval(load, 3000); return () => clearInterval(timer); }, [id]); // eslint-disable-line react-hooks/exhaustive-deps
  if (!project) return <Page title="Project">{error ? <Problem text={error} /> : <p className="text-faint">Loading…</p>}</Page>;
  // a Track is named after its first Task, and listed newest first
  const byAge = [...project.tasks].sort((a, b) => a.created - b.created);
  const groups = [...new Set(byAge.map((t) => t.track || t.id))].map((key) => byAge.filter((t) => (t.track || t.id) === key)).reverse();
  const tracks: Track[] = groups.filter((g) => g[0].track).map((g) => ({ id: g[0].track!, repo: g[0].repo, name: title(g[0]).slice(0, 40) }));
  const tasks = byAge.filter((t) => t.track).reverse().map((t) => ({ id: t.id, repo: t.repo, track: t.track!, name: title(t).slice(0, 40) }));
  // what a held Task still waits for, and how that one stands
  const waitsFor = (t: Task) => !t.waiting ? [] : project.tasks.filter((n) => t.needs?.includes(n.id) && !["pull_request_opened", "no_changes"].includes(n.status));
  // ended without a result, and the Owner has not said what to do about it
  const lost = (t: Task) => !t.dropped && !["queued", "running", "paused", "pull_request_opened", "no_changes"].includes(t.status);
  const answer = (t: Task, what: "retry" | "drop") => call("POST", `/api/tasks/${t.id}/${what}`, {}).then(load).catch((e) => setError(e.message));
  // a Track's present pull requests are those of the latest Task to have one in each repository
  const readiness = (group: Task[]) => {
    const prs = Object.values(Object.fromEntries(group.flatMap((t) => t.pull_requests).map((p) => [p.repo, p.url])));
    const done = prs.length > 0 && prs.every((url) => group.some((t) => t.ready?.includes(url)));
    const busy = group.some((t) => ["queued", "running", "paused"].includes(t.status));
    return { done, open: !!group[0].track && prs.length > 0 && !busy };
  };
  const act = (what: "ready" | "update", track: string) => { setError(""); return call("POST", `/api/projects/${id}/${what}`, { track }).then(load).catch((e) => { setError(e.message); load(); }); };
  const change = async (body: object) => { await call("POST", `/api/projects/${id}`, body); await load(); };

  return (
    <Page title={project.goal.split("\n")[0]}>
      {editing ? <div className="mb-8"><ProjectForm start={project} action="Save" save={async (goal, repos) => { await change({ goal, repos }); setEditing(false); }} /></div> : (
        <div className="-mt-5 mb-8">
          {project.goal.includes("\n") && <p className="mb-3 whitespace-pre-wrap text-dim">{project.goal.slice(project.goal.indexOf("\n") + 1).trim()}</p>}
          <div className="flex flex-wrap items-center gap-2">{project.repos.map((r) => <Chip key={r}>{r}</Chip>)}
            <span className="flex-1" />
            {project.usd !== undefined && <span className="text-xs text-faint tabular-nums">About ${project.usd.toFixed(2)} so far{project.unpriced ? `, ${project.unpriced} Task${project.unpriced > 1 ? "s" : ""} not priced` : ""}</span>}
            {project.mine && <>
              <Button onClick={() => setEditing(true)}>Edit</Button>
              <Button onClick={() => change({ archived: !project.archived }).catch((e) => setError(e.message))}>{project.archived ? "Restore" : "Archive"}</Button></>}
          </div>
        </div>)}
      <Problem text={error} />
      <Coordinator id={id} open={project.mine && !project.archived} tasks={project.tasks} tracks={tracks} />
      {project.archived ? <p className="mb-8 text-dim">This Project is archived. No new Tasks can be started in it.</p>
        : project.mine && <div className="mb-10"><Composer project={{ id: project.id, repos: project.repos, tracks, tasks }} heading="Start a task in this project" placeholder="Describe one piece of the work" /></div>}
      <section aria-labelledby="tasks">
        <h2 id="tasks" className="mb-2 text-xs text-faint">Tasks</h2>
        {groups.length === 0 ? <p className="rounded-2xl bg-surface px-4 py-4 text-dim">No tasks yet.</p> : groups.map((group) => (
          <ul key={group[0].id} aria-label={`Track: ${title(group[0])}`} className="mb-3 divide-y divide-line rounded-2xl bg-surface">
            {group.map((t) => (
              <li key={t.id} className="flex items-center gap-4 px-4 py-3">
                <a href={`#/tasks/${t.id}`} className="min-w-0 flex-1 hover:underline"><span className="block truncate">{title(t)}</span>
                  <span className={`block truncate text-xs ${toneText[line(t).tone]}`}>{waitsFor(t).length ? waitsFor(t).map((n) => `Held until "${title(n).slice(0, 40)}" succeeds (${line(n).text.toLowerCase()})`).join("; ") : line(t).text} · {t.repo}</span></a>
                {project.mine && !project.archived && lost(t) && <span className="flex shrink-0 gap-2">
                  <Button primary onClick={() => answer(t, "retry")}>Retry</Button>
                  <Button title="Also drops the Tasks that need this one" onClick={() => answer(t, "drop")}>Drop</Button></span>}
                {t.pull_requests.map((p) => <a key={p.url} href={p.url} target="_blank" rel="noreferrer" className="shrink-0 text-xs text-dim underline underline-offset-4 hover:text-ink">{p.repo.split("/").pop()} PR</a>)}
              </li>))}
            {(() => { const { done, open } = readiness(group), mine = project.mine && !project.archived;
              return (done || (open && mine)) && <li className="flex items-center justify-between gap-4 px-4 py-2 text-xs text-faint">
                <span className={done ? "text-ok" : ""}>{done ? "Marked ready for review" : "The pull request stays a draft until you say the Track is done."}</span>
                {open && mine && <span className="flex shrink-0 gap-2">
                  <Button title="Merge the default branch into this Track" onClick={() => act("update", group[0].track!)}>Update</Button>
                  {!done && <Button onClick={() => act("ready", group[0].track!)}>Mark ready</Button>}</span>}
              </li>; })()}
          </ul>))}
      </section>
    </Page>
  );
}
