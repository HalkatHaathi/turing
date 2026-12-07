"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { ArrowUp, Code2, Eye, Globe, GitPullRequest, Square, TerminalSquare, ShieldAlert } from "lucide-react";
import { call, Edit, Ev, LIVE, Provider, Task } from "@/lib/api";
import { Button, field, Problem, Status } from "./bits";

type Step = { key: number; kind: "you" | "agent" | "run" | "note" | "edits"; files?: Edit[]; text?: string; title?: string; body?: string; output?: string };

const describe = (c: { name: string; input: Record<string, unknown> }) => {
  if (c.name.startsWith("browser_")) return { title: "Browser " + c.name.slice(8), body: Object.values(c.input).join(" ") };
  const i = c.input;
  if (typeof i.command === "string") return { title: "Ran command", body: i.command };
  if (typeof i.path === "string") return { title: c.name.replace(/_/g, " "), body: i.path };
  return { title: c.name.replace(/_/g, " "), body: JSON.stringify(i) };
};

// The Event log is long and technical; the page shows what a person would want to follow.
export function steps(events: Ev[]): Step[] {
  const outputs = new Map<string, string>();
  for (const e of events) if (e.type === "tool_result") outputs.set(e.id as string, e.output ?? "");
  const out: Step[] = [];
  const open = new Map<string, Edit>(); // the latest edit of each file, which a decision settles
  events.forEach((e, key) => {
    const note = (text: string) => out.push({ key, kind: "note", text });
    if (e.type === "browser_taken") note("You took over the browser");
    if (e.type === "browser_returned") note("You handed the browser back");
    if (e.type === "message" || e.type === "followup") out.push({ key, kind: "you", text: e.text });
    else if (e.type === "reply") {
      if (e.text) out.push({ key, kind: "agent", text: e.text });
      for (const c of e.tool_calls ?? []) out.push({ key: key + out.length / 1e3, kind: "run", ...describe(c), output: outputs.get(c.id) });
    }
    else if (e.type === "change") {
      const files = (e.files ?? []).map((f) => ({ ...f }));
      files.forEach((f) => open.set(f.path, f));
      out.push({ key, kind: "edits", files });
    }
    else if (e.type === "review" && e.decision === "accept") { const f = open.get(e.path ?? ""); if (f) f.decision = "accepted"; }
    else if (e.type === "reverted") { const f = open.get(e.path ?? ""); if (f) f.decision = "reverted"; }
    else if (e.type === "approval_requested") note(`Waiting for approval: ${e.command ?? ""}`);
    else if (e.type === "approval") note(e.allow ? "Approved" : "Rejected");
    else if (e.type === "provider_switched") note(`Switched to ${e.name}`);
    else if (e.type === "stop_requested") note("Stop requested");
    else if (e.type === "interrupted") note(e.reason ?? "Interrupted");
    else if (e.type === "feedback") note(e.text ?? "");
    else if (e.type === "finished" && e.reason) note(e.reason);
  });
  return out;
}

function Edits({ s, live, act }: { s: Step; live: boolean; act: (what: string, body: object) => Promise<boolean> }) {
  return (
    <ul className="divide-y divide-line rounded-xl bg-surface" aria-label="Edits to review">
      {s.files!.map((f) => (
        <li key={f.path} className="flex flex-wrap items-center gap-x-3 gap-y-1 px-4 py-2.5">
          <span className="min-w-0 flex-1 truncate font-mono text-[13px]">{f.path}</span>
          <span className="text-xs text-faint">{f.status}{f.by === "command" ? " by a command" : ""}</span>
          <span className="text-xs tabular-nums"><span className="text-ok">+{f.added}</span> <span className="text-bad">−{f.removed}</span></span>
          {f.decision ? <span className="text-xs text-dim">{f.decision === "accepted" ? "Accepted" : "Reverted"}</span>
            : live && <span className="flex gap-1.5">
              <Button className="h-7 px-3 text-xs" onClick={() => act("review", { path: f.path, decision: "accept" })}>Accept</Button>
              <Button className="h-7 px-3 text-xs" onClick={() => act("review", { path: f.path, decision: "reject" })}>Reject</Button>
            </span>}
        </li>))}
    </ul>
  );
}

function Run({ s }: { s: Step }) {
  const lines = (s.output ?? "").split("\n");
  const long = lines.length > 12;
  return (
    <div className="rounded-xl bg-surface">
      <div className="flex items-center gap-2 px-4 pt-3 text-dim"><TerminalSquare size={14} aria-hidden />{s.title}</div>
      <pre className="overflow-x-auto px-4 py-2 font-mono text-[13px] whitespace-pre-wrap break-words text-ink">{s.body}</pre>
      {s.output !== undefined && (
        <details open={!long} className="border-t border-line">
          <summary className="cursor-pointer select-none px-4 py-2 text-xs text-faint">{long ? `Output, ${lines.length} lines` : "Output"}</summary>
          <pre className="max-h-96 overflow-auto px-4 pb-3 font-mono text-[13px] whitespace-pre-wrap break-words text-dim">{s.output || "(no output)"}</pre>
        </details>)}
    </div>
  );
}

export default function TaskView({ id }: { id: string }) {
  const [task, setTask] = useState<Task | null>(null);
  const [events, setEvents] = useState<Ev[]>([]);
  const [providers, setProviders] = useState<Provider[]>([]);
  const [text, setText] = useState(""), [error, setError] = useState(""), [missing, setMissing] = useState(false);
  const [pick, setPick] = useState("");
  const seen = useRef(0), end = useRef<HTMLDivElement>(null), stick = useRef(true);

  const poll = useCallback(async () => {
    try {
      setTask(await call<Task>("GET", `/api/tasks/${id}`));
      const more = await call<Ev[]>("GET", `/api/tasks/${id}/events?after=${seen.current}`);
      if (more.length) { seen.current += more.length; setEvents((old) => [...old, ...more]); }
    } catch (e) { if ((e as Error).message === "no such Task") setMissing(true); }
  }, [id]);

  useEffect(() => { poll(); const t = setInterval(poll, 1000); return () => clearInterval(t); }, [poll]);
  useEffect(() => { if (task?.status === "paused") call<Provider[]>("GET", "/api/providers").then((p) => { setProviders(p); setPick(task.provider ?? p[0]?.name ?? ""); }).catch(() => {}); }, [task?.status]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { if (stick.current) end.current?.scrollIntoView({ block: "end" }); }, [events]);

  const act = async (what: string, body: object = {}) => {
    setError("");
    try { await call("POST", `/api/tasks/${id}/${what}`, body); poll(); return true; } catch (e) { setError((e as Error).message); return false; }
  };

  if (missing) return <p className="p-8 text-dim">There is no such task.</p>;
  if (!task) return <p className="p-8 text-faint">Loading…</p>;

  const live = LIVE.includes(task.status);
  const finished = !live && task.status !== "paused";
  const list = steps(events);

  return (
    <div className="flex h-full flex-col">
      <header className="border-b border-line px-5 py-4 md:px-8">
        <div className="mx-auto flex max-w-3xl items-start justify-between gap-4">
          <div className="min-w-0">
            <h1 className="truncate text-base font-semibold">{task.repo}</h1>
            <p className="mt-0.5 flex flex-wrap items-center gap-x-3 text-dim"><Status status={task.status} />{task.creator && <span className="text-faint">{task.creator}</span>}</p>
          </div>
          {task.editor && <a href={`/editor/${task.id}/`} target="_blank" rel="noreferrer"
            className="inline-flex h-9 shrink-0 items-center gap-2 rounded-full bg-raised px-4 text-sm font-medium hover:bg-line"><Code2 size={14} aria-hidden />Open editor</a>}
          {task.watch && <a href={`/browser/${task.id}/`} target="_blank" rel="noreferrer"
            className="inline-flex h-9 shrink-0 items-center gap-2 rounded-full bg-raised px-4 text-sm font-medium hover:bg-line"><Globe size={14} aria-hidden />Watch browser</a>}
          {live && task.browser && <Button aria-pressed={task.browser === "person"} className={task.browser === "person" ? "ring-1 ring-dim" : ""}
            onClick={async () => { const take = task.browser !== "person";
              if (await act("browser", { control: take ? "person" : "agent" }) && take) window.open(`/browser/${task.id}/`, "_blank"); }}>{task.browser === "person" ? "Hand browser back" : "Take over browser"}</Button>}
          {live && <div className="flex shrink-0 gap-2">
            <Button aria-pressed={task.mode === "review"} onClick={() => act("mode", { mode: task.mode === "review" ? "auto" : "review" })}
              className={task.mode === "review" ? "ring-1 ring-dim" : ""}><Eye size={14} aria-hidden />Review {task.mode === "review" ? "on" : "off"}</Button>
            <Button onClick={() => act("stop")}><Square size={14} aria-hidden />Stop</Button>
          </div>}
        </div>
      </header>

      <div className="min-h-0 flex-1 overflow-y-auto px-5 py-6 md:px-8" onScroll={(e) => { const el = e.currentTarget; stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80; }}>
        <div className="mx-auto flex max-w-3xl flex-col gap-4">
          <p className="rounded-xl bg-raised px-4 py-3 whitespace-pre-wrap">{task.request}</p>
          {list.map((s) => s.kind === "run" ? <Run key={s.key} s={s} />
            : s.kind === "edits" ? <Edits key={s.key} s={s} live={live} act={act} />
            : s.kind === "you" ? <p key={s.key} className="self-end max-w-[85%] rounded-xl bg-raised px-4 py-3 whitespace-pre-wrap">{s.text}</p>
            : s.kind === "agent" ? <p key={s.key} className="whitespace-pre-wrap">{s.text}</p>
            : <p key={s.key} className="text-xs text-faint">{s.text}</p>)}
          {task.reason && !live && <p className="text-dim">{task.reason}</p>}
          {task.pending_approval && (
            <div role="alert" className="rounded-xl bg-surface p-4">
              <p className="flex items-center gap-2 font-medium"><ShieldAlert size={16} className="text-warn" aria-hidden />The agent wants to run a risky command</p>
              <pre className="my-3 overflow-x-auto rounded-lg bg-ground px-3 py-2 font-mono text-[13px] whitespace-pre-wrap break-words">{task.pending_approval.command}</pre>
              <p className="mb-3 text-dim">{task.pending_approval.reason}</p>
              <div className="flex gap-2"><Button primary onClick={() => act("approve", { allow: true })}>Approve</Button><Button onClick={() => act("approve", { allow: false })}>Reject</Button></div>
            </div>)}
          {task.pull_request && (
            <a href={task.pull_request} target="_blank" rel="noreferrer" className="flex items-center gap-3 rounded-xl bg-surface p-4 hover:bg-raised">
              <GitPullRequest size={18} className="text-ok" aria-hidden /><span className="min-w-0"><span className="block font-medium">Pull request opened</span><span className="block truncate text-dim">{task.pull_request}</span></span>
            </a>)}
          <div ref={end} />
        </div>
      </div>

      {(live || task.status === "paused" || (finished && task.pull_request)) && (
        <footer className="border-t border-line px-5 py-4 md:px-8">
          <div className="mx-auto flex max-w-3xl flex-col gap-3">
            <Problem text={error} />
            {task.status === "paused" && (
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-dim">Paused. Pick a model and carry on:</span>
                <select aria-label="Model" className="h-9 rounded-full bg-raised px-3" value={pick} onChange={(e) => setPick(e.target.value)}>
                  {providers.map((p) => <option key={p.name} value={p.name}>{p.name} · {p.model}</option>)}
                </select>
                <Button primary onClick={async () => { if (await act("switch-provider", { name: pick })) await act("resume"); }}>Switch and continue</Button>
                <Button onClick={() => act("resume")}>Continue</Button>
              </div>)}
            {(live || finished) && (
              <form className="flex items-end gap-2" onSubmit={async (e) => { e.preventDefault(); if (!text.trim()) return;
                if (await act(live ? "message" : "follow-up", live ? { text } : { message: text })) setText(""); }}>
                <textarea aria-label={live ? "Message the agent" : "More work on this pull request"} rows={2} className={`${field} resize-none`} value={text} onChange={(e) => setText(e.target.value)}
                  placeholder={live ? "Tell the agent something. It reads this before its next step." : "Ask for more work on this pull request"}
                  onKeyDown={(e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) e.currentTarget.form?.requestSubmit(); }} />
                <button aria-label="Send" className="grid size-9 shrink-0 place-items-center rounded-full bg-ink text-ground hover:bg-white disabled:opacity-40" disabled={!text.trim()}><ArrowUp size={16} /></button>
              </form>)}
          </div>
        </footer>)}
    </div>
  );
}
