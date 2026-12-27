"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import dynamic from "next/dynamic";
import type { DockviewApi } from "dockview-react";
import { ArrowUp, GitBranch, ListTodo, LoaderCircle, FileCode, FileDiff, BookOpen, FolderTree, Plus, GitPullRequest, Globe, ChartNoAxesColumn, MessageSquare, ShieldAlert, Square, SquareTerminal, Upload } from "lucide-react";
import { call, compact, Ev, line, LIVE, numberOf, Provider, readFile, shortName, Task, title } from "@/lib/api";
import { parse } from "@/lib/diff";
import { Button, Problem, ToneDot, toneText } from "./bits";
import { Edits, grouped, Reply, Runs, steps } from "./Steps";
import { LiveContext, OpenFile, PaneId, PANES } from "./panes/context";

const Panes = dynamic(() => import("./Panes"), { ssr: false });
const ICONS = { files: FolderTree, editor: FileCode, terminal: SquareTerminal, browser: Globe, changes: FileDiff, branches: GitBranch, background: ListTodo, context: BookOpen, insights: ChartNoAxesColumn };
type HandEdits = { repos: { repo: string; patch: string }[]; version: string };

export default function TaskView({ id }: { id: string }) {
  const [task, setTask] = useState<Task | null>(null);
  const [events, setEvents] = useState<Ev[]>([]);
  const [providers, setProviders] = useState<Provider[]>([]);
  const [text, setText] = useState(""), [error, setError] = useState(""), [missing, setMissing] = useState(false);
  const [pick, setPick] = useState("");
  const [files, setFiles] = useState<OpenFile[]>([]), [active, setActive] = useState("");
  const [open, setOpen] = useState<string[]>([]), [wide, setWide] = useState(true), [narrow, setNarrow] = useState<PaneId | null>(null);
  const [width, setWidth] = useState(460), [pushing, setPushing] = useState<HandEdits | null>(null);
  const saving = useRef(new Set<string>()), seen = useRef(0), end = useRef<HTMLDivElement>(null), stick = useRef(true);
  const dock = useRef<DockviewApi | null>(null), dialog = useRef<HTMLDialogElement>(null);

  const poll = useCallback(async () => {
    try {
      setTask(await call<Task>("GET", `/api/tasks/${id}`));
      const from = seen.current;
      const more = await call<Ev[]>("GET", `/api/tasks/${id}/events?after=${from}`);
      if (more.length && from === seen.current) { seen.current += more.length; setEvents((old) => [...old, ...more]); }
    } catch (e) { if ((e as Error).message === "no such Task") setMissing(true); }
  }, [id]);

  useEffect(() => { poll(); const t = setInterval(poll, 1000); return () => clearInterval(t); }, [poll]);
  useEffect(() => { if (task?.status === "paused") call<Provider[]>("GET", "/api/providers").then((p) => { setProviders(p); setPick(task.provider ?? p[0]?.name ?? ""); }).catch(() => {}); }, [task?.status]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { if (stick.current) end.current?.scrollIntoView({ block: "end" }); }, [events]);
  useEffect(() => {
    const media = matchMedia("(min-width: 1024px)"), sync = () => setWide(media.matches);
    sync(); media.addEventListener("change", sync);
    setWidth(Number(localStorage.getItem("chat-width")) || 460);
    return () => media.removeEventListener("change", sync);
  }, []);
  const docked = wide && task?.kind !== "ask"; // a question has no Sandbox, so nothing to dock beside it
  useEffect(() => { if (!docked) dock.current = null; }, [docked]);
  const unsaved = files.some((f) => f.text !== f.saved);
  useEffect(() => {
    if (!unsaved) return;
    const warn = (e: BeforeUnloadEvent) => e.preventDefault();
    addEventListener("beforeunload", warn);
    return () => removeEventListener("beforeunload", warn);
  }, [unsaved]);

  const act = async (what: string, body: object = {}) => {
    setError("");
    try { await call("POST", `/api/tasks/${id}/${what}`, body); poll(); return true; } catch (e) { setError((e as Error).message); return false; }
  };

  const patch = (path: string, change: Partial<OpenFile>) => setFiles((all) => all.map((f) => f.path === path ? { ...f, ...change } : f));
  const read = async (path: string): Promise<OpenFile> => {
    const r = await call<{ content?: string; version?: string; binary?: boolean; large?: boolean }>("GET", `/api/tasks/${id}/file?path=${encodeURIComponent(path)}`);
    const note = r.binary ? "This is a binary file, so it is not shown." : r.large ? "This file is too large to show here. Open it in VS Code or the terminal." : undefined;
    // the editor works in plain newlines; Windows line endings are put back on saving
    const crlf = !!r.content?.includes("\r\n"), content = (r.content ?? "").replace(/\r\n/g, "\n");
    return { path, text: content, saved: content, version: r.version ?? "", note, crlf };
  };
  const show = useCallback((pane: PaneId) => {
    if (dock.current) import("./Panes").then((m) => m.openPane(dock.current!, pane));
    setNarrow(pane);
  }, []);
  const openFile = async (path: string) => {
    show("editor");
    const there = files.find((f) => f.path === path);
    setActive(path);
    if (there && there.text !== there.saved) return; // unsaved work is not read over
    try { const file = await read(path); setFiles((all) => all.some((f) => f.path === path) ? all.map((f) => f.path === path && f.text === f.saved ? file : f) : [...all, file]); }
    catch (e) { setError((e as Error).message); }
  };
  const save = async (path: string) => {
    const file = files.find((f) => f.path === path);
    if (!file || file.text === file.saved || saving.current.has(path)) return;
    saving.current.add(path);
    try {
      const { version } = await call<{ version: string }>("POST", `/api/tasks/${id}/file`, { path, content: file.crlf ? file.text.replace(/\n/g, "\r\n") : file.text, version: file.version });
      patch(path, { saved: file.text, version, error: undefined });
    } catch (e) { patch(path, { error: (e as Error).message }); }
    finally { saving.current.delete(path); }
  };
  const closeFile = (path: string) => {
    const file = files.find((f) => f.path === path);
    if (file && file.text !== file.saved && !confirm(`Close ${path} and lose what you have not saved?`)) return;
    const rest = files.filter((f) => f.path !== path);
    setFiles(rest);
    if (active === path) setActive(rest[rest.length - 1]?.path ?? "");
  };

  const handEdits = () => call<HandEdits>("GET", `/api/tasks/${id}/edits`);
  // a follow-up or resume starts a fresh Sandbox, so anything only in this one is lost
  const mayDiscard = async () => {
    if (!task?.editor || !task.mine) return true;
    // only a single repository with its pull request just delivered can say for certain that nothing was changed
    const clean = task.status === "pull_request_opened" && !task.attach.length && !unsaved
      && (await handEdits().then((r) => !r.repos.length).catch(() => false));
    return clean || confirm("Carrying on starts a fresh Sandbox. Anything you changed in this one and did not push is lost. Continue?");
  };

  if (missing) return <p className="p-8 text-dim">There is no such task.</p>;
  if (!task) return <p className="p-8 text-faint">Loading…</p>;

  const live = LIVE.includes(task.status);
  const finished = !live && task.status !== "paused";
  const list = steps(events);
  // background commands the Event log has started and not ended
  const running = live ? events.filter((e) => e.type === "job").length - events.filter((e) => e.type === "job_ended").length : 0;
  const l = line(task);
  const used = task.tokens.window ? Math.min(1, task.tokens.context / task.tokens.window) : 0;
  const last = list[list.length - 1];
  const ready = events.map((e) => e.type).lastIndexOf(task.kind === "ask" ? "source" : "sandbox_ready") > events.map((e) => e.type).lastIndexOf("attempt");
  const link = "inline-flex h-7 items-center gap-1.5 rounded-md bg-raised px-2.5 text-xs hover:bg-line";
  const takeOver = async (take: boolean) => { await act("browser", { control: take ? "person" : "agent" }); };

  const chat = (
    <section aria-label="Conversation" className="flex h-full min-h-0 min-w-0 flex-col">
      <div className="min-h-0 flex-1 overflow-y-auto px-4 py-5" onScroll={(e) => { const el = e.currentTarget; stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80; }}>
        <div className="mx-auto flex max-w-2xl flex-col gap-3">
          <p className="self-end max-w-[85%] rounded-2xl bg-side px-4 py-2.5 whitespace-pre-wrap">{task.request}</p>
          {grouped(list).map((s) => Array.isArray(s) ? <Runs key={s[0].key} runs={s} running={live && s[s.length - 1] === last && last.output === undefined} />
            : s.kind === "you" ? <p key={s.key} className="self-end max-w-[85%] rounded-2xl bg-side px-4 py-2.5 whitespace-pre-wrap">{s.text}</p>
            : s.kind === "agent" ? <Reply key={s.key} text={s.text!} />
            : s.kind === "edits" ? <Edits key={s.key} s={s} live={live && !!task.mine} act={act} />
            : <p key={s.key} className="text-xs text-faint">{s.text}</p>)}
          {live && !task.pending_approval && !(last?.kind === "run" && last.output === undefined) && (
            <p role="status" className="flex items-center gap-2 text-[13px] text-dim"><LoaderCircle size={14} className="animate-spin text-accent" aria-hidden />
              {task.status === "queued" ? "Waiting to start…" : ready ? "Thinking…" : task.kind === "ask" ? "Reading the latest code…" : `Cloning ${task.repo} and setting up the Sandbox…`}</p>)}
          {task.pending_approval && (
            <div role="alert" className="rounded-xl border border-warn/60 bg-surface p-4">
              <p className="flex items-center gap-2 font-medium"><ShieldAlert size={16} className="text-warn" aria-hidden />The agent wants to run a risky command</p>
              <pre className="my-3 overflow-x-auto rounded-lg bg-side px-3 py-2 font-mono text-[13px] whitespace-pre-wrap break-words">{task.pending_approval.command}</pre>
              <p className="mb-3 text-dim">{task.pending_approval.reason}</p>
              {task.mine && <div className="flex gap-2"><Button primary onClick={async () => { if (task.status !== "paused" || await mayDiscard()) await act("approve", { allow: true }); }}>Approve</Button><Button onClick={async () => { if (task.status !== "paused" || await mayDiscard()) await act("approve", { allow: false }); }}>Reject</Button></div>}
            </div>)}
          {task.pull_requests.map((p) => (
            <a key={p.url} href={p.url} target="_blank" rel="noreferrer" className="flex items-center gap-3 rounded-xl border border-line bg-surface p-3 hover:bg-raised">
              <GitPullRequest size={18} className="text-ok" aria-hidden /><span className="min-w-0 flex-1"><span className="block font-medium">{task.pull_requests.length > 1 ? `${shortName(p.repo)} ` : task.direct ? `Committed to ${task.branch}${numberOf(p.url) ? " · pull request " : ""}` : "Pull request "}{numberOf(p.url) ? `#${numberOf(p.url)}` : ""}</span><span className="block truncate text-xs text-faint">{p.url}</span></span>
              <span className="text-xs tabular-nums"><span className="text-ok">+{p.added}</span> <span className="text-bad">−{p.removed}</span></span>
            </a>))}
          <div ref={end} />
        </div>
      </div>
      <footer className="px-4 pb-4 pt-2">
        <div className="mx-auto flex max-w-2xl flex-col gap-2">
          <Problem text={error} />
          {task.mine && task.status === "paused" && (
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-dim">Paused. Pick a model and carry on:</span>
              <select aria-label="Model" className="h-9 rounded-lg bg-raised px-3" value={pick} onChange={(e) => setPick(e.target.value)}>
                {providers.map((p) => <option key={p.name} value={p.name}>{p.name}</option>)}
              </select>
              <Button primary onClick={async () => { if (await mayDiscard() && await act("switch-provider", { name: pick })) await act("resume"); }}>Switch and continue</Button>
              <Button onClick={async () => { if (await mayDiscard()) await act("resume"); }}>Continue</Button>
            </div>)}
          {task.mine && (live || finished) && (
            <form className="flex items-end gap-2 rounded-3xl border border-line bg-surface p-2.5" onSubmit={async (e) => { e.preventDefault(); if (!text.trim()) return;
              if (!live && !(await mayDiscard())) return;
              if (await act(live ? "message" : "follow-up", live ? { text } : { message: text })) setText(""); }}>
              {live && (
                <label className="grid size-9 shrink-0 cursor-pointer place-items-center rounded-full text-dim hover:bg-raised hover:text-ink focus-within:ring-1 focus-within:ring-line" title="Add a file only this Task will see. Files named .env or holding private keys are refused; secrets inside ordinary files are not detected.">
                  <input type="file" aria-label="Add a file for this Task" className="sr-only" onChange={async (e) => {
                    const file = e.target.files?.[0]; e.target.value = ""; if (file) await act("context", await readFile(file)); }} /><Plus size={19} aria-hidden /></label>)}
              <textarea aria-label={live ? "Message the agent" : task.kind === "ask" ? "Follow-up question" : task.direct ? "More work on this branch" : task.pull_requests.length ? "More work on this pull request" : "Carry on with this task"} rows={1} className="block max-h-60 min-w-0 flex-1 resize-none field-sizing-content bg-transparent px-1 py-1.5 outline-none placeholder:text-faint" value={text} onChange={(e) => setText(e.target.value)}
                placeholder={live ? "Tell the agent something. It reads this before its next step." : task.kind === "ask" ? "Ask a follow-up question" : task.direct ? "Ask for more work on this branch" : task.pull_requests.length ? "Ask for more work on this pull request" : "Tell the agent to carry on, or what to do differently"}
                onKeyDown={(e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) e.currentTarget.form?.requestSubmit(); }} />
              {live && <button type="button" aria-label="Stop" title="Stop" onClick={() => act("stop")} className="grid size-9 shrink-0 place-items-center rounded-full bg-raised hover:bg-line"><Square size={13} /></button>}
              <button aria-label="Send" className="grid size-9 shrink-0 place-items-center rounded-full bg-accent text-side hover:brightness-110 disabled:opacity-30" disabled={!text.trim()}><ArrowUp size={16} /></button>
            </form>)}
          <div className="flex items-center justify-end gap-1 px-2 text-[13px]">
            <span className="px-1.5">{task.provider}</span>
            {live && task.mine && <button className="h-7 rounded-md px-1.5 text-dim hover:bg-raised hover:text-ink" aria-pressed={task.mode === "review"} title={task.mode === "review" ? "You see each edit as it happens and can reject it" : "Edits are made without asking. Click to review each one"}
              onClick={() => act("mode", { mode: task.mode === "review" ? "auto" : "review" })}>{task.mode === "review" ? "Review" : "Auto"}</button>}
            <button onClick={() => show("context")} aria-label={`Context ${Math.round(used * 100)}% full`} className="grid size-7 place-items-center rounded-md hover:bg-raised"
              title={`Context ${task.tokens.context.toLocaleString()} of ${(task.tokens.window ?? 0).toLocaleString()} tokens. So far ${compact(task.tokens.input)} in (${compact(task.tokens.cached)} cached), ${compact(task.tokens.output)} out`}>
              <span aria-hidden className="size-4 rounded-full [mask:radial-gradient(farthest-side,transparent_55%,#000_60%)]" style={{ background: `conic-gradient(var(--color-accent) ${used}turn, var(--color-line) 0)` }} />
            </button>
          </div>
        </div>
      </footer>
    </section>
  );

  const resize = (next: number) => { const w = Math.max(300, Math.min(next, innerWidth - 600)); setWidth(w); localStorage.setItem("chat-width", String(w)); };

  return (
    <LiveContext.Provider value={{ task, files, active, openFile, setActive, closeFile, save, takeOver,
      edit: (path, value) => patch(path, { text: value }),
      reload: (path) => { read(path).then((f) => patch(path, { ...f, error: undefined })).catch((e) => patch(path, { error: e.message })); },
      startSandbox: async () => {
        setError("");
        try { const { notes } = await call<{ notes: string[] }>("POST", `/api/tasks/${id}/sandbox`, {}); setFiles((all) => all.filter((f) => f.text !== f.saved)); if (notes.length) setError(notes.join("\n")); await poll(); }
        catch (e) { setError((e as Error).message); }
      } }}>
      <div className="flex h-full min-h-0 flex-col">
        <header className="flex flex-wrap items-center gap-x-3 gap-y-2 border-b border-line px-4 py-2">
          <div className="min-w-40 flex-1">
            <h1 className="truncate text-sm font-semibold">{title(task)}</h1>
            <p className={`flex items-center gap-1.5 truncate text-xs ${toneText[l.tone]}`}><ToneDot tone={l.tone} />{l.text}<span className="text-faint">· {task.repo}</span>
              {task.branch && <button onClick={() => show("branches")} title="Show the branches" className="truncate text-faint hover:text-ink">· on {task.branch}</button>}</p>
          </div>
          {task.pull_requests.map((p) => <a key={p.url} href={p.url} target="_blank" rel="noreferrer" className={link}><GitPullRequest size={13} className="text-ok" aria-hidden />{task.pull_requests.length > 1 ? `${shortName(p.repo)} ` : ""}{numberOf(p.url) ? `#${numberOf(p.url)}` : task.direct ? "Branch" : "Pull request"}</a>)}
          {task.status === "pull_request_opened" && task.editor && (
            <button className={link} onClick={async () => { setError(""); try { setPushing(await handEdits()); dialog.current?.showModal(); } catch (e) { setError((e as Error).message); } }}><Upload size={13} aria-hidden />Push my changes</button>)}
          <div role="toolbar" aria-label="Panes" className="flex gap-0.5 rounded-lg bg-side p-0.5">
            {!docked && <button aria-label="Conversation" aria-pressed={!narrow} onClick={() => setNarrow(null)} className={`rounded-md p-1.5 ${!narrow ? "bg-raised text-ink" : "text-faint"}`}><MessageSquare size={15} /></button>}
            {(Object.keys(PANES) as PaneId[]).filter((p) => (p !== "insights" || task.mine) && (task.kind !== "ask" || p === "context" || p === "branches" || p === "insights")).map((p) => {
              const Icon = ICONS[p], on = docked ? open.includes(p) : narrow === p;
              const name = p === "background" && running > 0 ? `${PANES[p]}, ${running} running` : PANES[p];
              return <button key={p} aria-label={name} title={name} aria-pressed={on}
                onClick={() => !docked ? setNarrow(p) : on ? dock.current?.getPanel(p)?.api.close() : show(p)}
                className={`flex items-center gap-1 rounded-md p-1.5 ${on ? "bg-raised text-ink" : "text-faint hover:text-ink"}`}><Icon size={15} />
                {p === "background" && running > 0 && <span aria-hidden className="text-xs leading-none tabular-nums text-accent">{running}</span>}</button>;
            })}
          </div>
        </header>

        {docked ? (
          <div className="flex min-h-0 flex-1">
            <div style={open.length ? { width } : undefined} className={open.length ? "shrink-0" : "min-w-0 flex-1"}>{chat}</div>
            {open.length > 0 && <div role="separator" aria-orientation="vertical" aria-label="Resize conversation" aria-valuenow={width} tabIndex={0}
              className="w-1 shrink-0 cursor-col-resize border-l border-line hover:bg-accent/50"
              onKeyDown={(e) => { if (e.key === "ArrowLeft") resize(width - 30); if (e.key === "ArrowRight") resize(width + 30); }}
              onPointerDown={(e) => e.currentTarget.setPointerCapture(e.pointerId)}
              onPointerMove={(e) => { if (e.currentTarget.hasPointerCapture(e.pointerId)) resize(e.clientX - e.currentTarget.parentElement!.getBoundingClientRect().left); }} />}
            <div className={open.length ? "min-w-0 flex-1" : "w-0 overflow-hidden"}><Panes onReady={(api) => { dock.current = api; }} onPanes={setOpen} /></div>
          </div>
        ) : <div className="min-h-0 flex-1">{narrow ? <Panes only={narrow} /> : chat}</div>}

        <dialog ref={dialog} aria-label="Push my changes" className="m-auto w-[min(44rem,92vw)] rounded-xl border border-line bg-surface p-4 text-ink backdrop:bg-black/60">
          {!pushing?.repos.length ? <p className="mb-4 text-dim">There are no hand edits to push.</p> : <>
            <p className="mb-3 text-dim">This is added to the pull request as one commit. The agent has not tested it.</p>
            <div className="mb-4 max-h-[55vh] overflow-auto rounded-lg border border-line bg-side font-mono text-xs">
              {pushing.repos.map((r) => parse(r.patch).map((f) => (
                <div key={r.repo + f.path}>
                  <p className="sticky top-0 bg-raised px-3 py-1">{pushing.repos.length > 1 ? `${shortName(r.repo)}/` : ""}{f.path}</p>
                  {f.lines.map((x, i) => <div key={i} className={`whitespace-pre px-3 ${x.kind === "add" ? "bg-ok/10" : x.kind === "del" ? "bg-bad/10" : "text-faint"}`}>{x.kind === "add" ? "+" : x.kind === "del" ? "−" : " "}{x.text}</div>)}
                </div>)))}
            </div></>}
          <div className="flex justify-end gap-2">
            <Button onClick={() => dialog.current?.close()}>Close</Button>
            {!!pushing?.repos.length && <Button primary onClick={async () => { dialog.current?.close(); await act("push-edits", { version: pushing.version }); }}>Push to pull request</Button>}
          </div>
        </dialog>
      </div>
    </LiveContext.Provider>
  );
}
