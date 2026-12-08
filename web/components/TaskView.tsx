"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { ArrowUp, Eye, GitPullRequest, Square, TerminalSquare, ShieldAlert } from "lucide-react";
import { call, Edit, Ev, line, LIVE, numberOf, prNumber, Provider, shortName, Task, title } from "@/lib/api";
import { Button, field, Problem, ToneDot, toneText } from "./bits";
import Diff from "./Diff";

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
    else if (e.type === "comments") note(`${(e.items as unknown[]).length} comments on the pull request passed to the agent${e.skipped ? `, ${e.skipped} not (bots, or people without write access to a public repository)` : ""}`);
    else if (e.type === "base_moved") note("The repository changed meanwhile: starting again from its latest code");
    else if (e.type === "renewed") note(`The earlier pull request was ${e.state === "merged" ? "merged" : "closed"}: working from the latest code on a new branch`);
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
  const [pick, setPick] = useState(""), [tab, setTab] = useState("worklog"), [side, setSide] = useState(false);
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
  const l = line(task);
  const chat = list.filter((x) => x.kind === "you" || x.kind === "agent" || x.kind === "note");
  const work = list.filter((x) => x.kind === "run" || x.kind === "edits");
  const tabs = [["worklog", "Worklog"], ["changes", `Changes${task.added + task.removed ? ` +${task.added} −${task.removed}` : ""}`],
    ...(task.pull_requests.length ? [["pr", task.pull_requests.length > 1 ? `${task.pull_requests.length} PRs` : `PR${prNumber(task) ? " #" + prNumber(task) : ""}`]] : []),
    ...(task.editor ? [["editor", "Editor"]] : []), ...(task.watch ? [["browser", "Browser"]] : [])];
  const current = tabs.some(([k]) => k === tab) ? tab : "worklog";
  const link = "inline-flex h-8 items-center gap-1.5 rounded-full bg-raised px-3 text-[13px] hover:bg-line";

  return (
    <div className="flex h-full flex-col">
      <header className="flex flex-wrap items-center gap-x-4 gap-y-2 border-b border-line px-5 py-3">
        <div className="min-w-0 flex-1">
          <h1 className="truncate text-base font-semibold">{title(task)}</h1>
          <p className={`flex items-center gap-1.5 text-xs ${toneText[l.tone]}`}><ToneDot tone={l.tone} />{l.text}<span className="text-faint">· {task.repo}</span></p>
        </div>
        {task.pull_requests.map((p) => <a key={p.url} href={p.url} target="_blank" rel="noreferrer" className={link}><GitPullRequest size={13} className="text-ok" aria-hidden />{task.pull_requests.length > 1 ? `${shortName(p.repo)} ` : ""}{numberOf(p.url) ? `#${numberOf(p.url)}` : "Pull request"}</a>)}
        {live && task.browser && <Button className="h-8 text-[13px]" aria-pressed={task.browser === "person"} onClick={async () => { const take = task.browser !== "person";
          if (await act("browser", { control: take ? "person" : "agent" }) && take) setTab("browser"); }}>{task.browser === "person" ? "Hand browser back" : "Take over browser"}</Button>}
        {live && <>
          <Button className="h-8 text-[13px]" aria-pressed={task.mode === "review"} onClick={() => act("mode", { mode: task.mode === "review" ? "auto" : "review" })}><Eye size={13} aria-hidden />Review {task.mode === "review" ? "on" : "off"}</Button>
          <Button className="h-8 text-[13px]" onClick={() => act("stop")}><Square size={13} aria-hidden />Stop</Button></>}
        <button className={`${link} lg:hidden`} onClick={() => setSide(!side)} aria-pressed={side}>{side ? "Conversation" : "Details"}</button>
      </header>

      <div className="grid min-h-0 flex-1 lg:grid-cols-[minmax(340px,5fr)_minmax(0,7fr)]">
        <section aria-label="Conversation" className={`${side ? "hidden" : "flex"} min-h-0 flex-col lg:flex lg:border-r lg:border-line`}>
          <div className="min-h-0 flex-1 overflow-y-auto px-5 py-6" onScroll={(e) => { const el = e.currentTarget; stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80; }}>
            <div className="mx-auto flex max-w-2xl flex-col gap-4">
              <p className="self-end max-w-[85%] rounded-2xl bg-raised px-4 py-3 whitespace-pre-wrap">{task.request}</p>
              {chat.map((s) => s.kind === "you" ? <p key={s.key} className="self-end max-w-[85%] rounded-2xl bg-raised px-4 py-3 whitespace-pre-wrap">{s.text}</p>
                : s.kind === "agent" ? <p key={s.key} className="whitespace-pre-wrap">{s.text}</p>
                : <p key={s.key} className="text-xs text-faint">{s.text}</p>)}
              {work.length > 0 && <button onClick={() => { setTab("worklog"); setSide(true); }} className="self-start rounded-full bg-surface px-3 py-1.5 text-xs text-dim hover:text-ink">{work.length} steps in the worklog</button>}
              {task.reason && !live && <p className={task.kind === "ask" ? "whitespace-pre-wrap rounded-2xl bg-surface p-4" : "text-dim"}>{task.reason}</p>}
              {task.pending_approval && (
                <div role="alert" className="rounded-xl bg-surface p-4">
                  <p className="flex items-center gap-2 font-medium"><ShieldAlert size={16} className="text-warn" aria-hidden />The agent wants to run a risky command</p>
                  <pre className="my-3 overflow-x-auto rounded-lg bg-ground px-3 py-2 font-mono text-[13px] whitespace-pre-wrap break-words">{task.pending_approval.command}</pre>
                  <p className="mb-3 text-dim">{task.pending_approval.reason}</p>
                  <div className="flex gap-2"><Button primary onClick={() => act("approve", { allow: true })}>Approve</Button><Button onClick={() => act("approve", { allow: false })}>Reject</Button></div>
                </div>)}
              {task.pull_requests.map((p) => (
                <a key={p.url} href={p.url} target="_blank" rel="noreferrer" className="flex items-center gap-3 rounded-xl bg-surface p-4 hover:bg-raised">
                  <GitPullRequest size={18} className="text-ok" aria-hidden /><span className="min-w-0 flex-1"><span className="block font-medium">{task.pull_requests.length > 1 ? `${shortName(p.repo)} ` : "Pull request "}{numberOf(p.url) ? `#${numberOf(p.url)}` : ""}</span><span className="block truncate text-dim">{p.url}</span></span>
                  <span className="text-xs tabular-nums"><span className="text-ok">+{p.added}</span> <span className="text-bad">−{p.removed}</span></span>
                </a>))}
              <div ref={end} />
            </div>
          </div>
          {(live || task.status === "paused" || (finished && task.pull_requests.length > 0)) && (
            <footer className="border-t border-line px-5 py-4">
              <div className="mx-auto flex max-w-2xl flex-col gap-3">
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
                  <form className="flex items-end gap-2 rounded-2xl bg-surface p-2 ring-1 ring-line focus-within:ring-dim" onSubmit={async (e) => { e.preventDefault(); if (!text.trim()) return;
                    if (await act(live ? "message" : "follow-up", live ? { text } : { message: text })) setText(""); }}>
                    <textarea aria-label={live ? "Message the agent" : "More work on this pull request"} rows={2} className="block w-full resize-none bg-transparent px-2 py-1.5 outline-none placeholder:text-faint" value={text} onChange={(e) => setText(e.target.value)}
                      placeholder={live ? "Tell the agent something. It reads this before its next step." : "Ask for more work on this pull request"}
                      onKeyDown={(e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) e.currentTarget.form?.requestSubmit(); }} />
                    <button aria-label="Send" className="grid size-8 shrink-0 place-items-center rounded-full bg-ink text-ground hover:bg-white disabled:opacity-30" disabled={!text.trim()}><ArrowUp size={16} /></button>
                  </form>)}
              </div>
            </footer>)}
        </section>

        <section aria-label="Details" className={`${side ? "flex" : "hidden"} min-h-0 min-w-0 flex-col lg:flex`}>
          <div role="tablist" className="flex gap-1 overflow-x-auto border-b border-line px-3 py-2">
            {tabs.map(([k, name]) => <button key={k} role="tab" aria-selected={current === k} onClick={() => setTab(k)}
              className={`shrink-0 rounded-lg px-3 py-1.5 text-[13px] ${current === k ? "bg-raised text-ink" : "text-dim hover:text-ink"}`}>{name}</button>)}
          </div>
          <div className="min-h-0 flex-1 overflow-y-auto">
            {current === "worklog" && (work.length === 0 ? <p className="p-6 text-dim">Nothing done yet. Commands and edits appear here as the agent works.</p>
              : <div className="flex flex-col gap-3 p-4">{work.map((s) => s.kind === "run" ? <Run key={s.key} s={s} /> : <Edits key={s.key} s={s} live={live} act={act} />)}</div>)}
            {current === "changes" && <Diff id={id} version={`${task.updated}`} />}
            {current === "pr" && <ul className="flex flex-col gap-3 p-6">{task.pull_requests.map((p) => (
              <li key={p.url} className="flex items-center gap-4"><span className="min-w-0 flex-1 truncate">{p.repo}</span>
                <span className="text-xs tabular-nums"><span className="text-ok">+{p.added}</span> <span className="text-bad">−{p.removed}</span></span>
                <a href={p.url} target="_blank" rel="noreferrer" className={link}>Open on GitHub</a></li>))}</ul>}
            {current === "editor" && <iframe title="Editor" src={`/editor/${task.id}/`} className="h-full w-full border-0" />}
            {current === "browser" && <iframe title="Browser" src={`/browser/${task.id}/`} className="h-full w-full border-0" />}
          </div>
        </section>
      </div>
    </div>
  );
}
