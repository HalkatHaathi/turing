"use client";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";
import rehypeHighlight from "rehype-highlight";
import { ChevronRight, FileDiff, FilePen, FileText, FlaskConical, Globe, LoaderCircle, SquareTerminal, Wrench } from "lucide-react";
import { compact, Edit, Ev } from "@/lib/api";
import { Button } from "./bits";

export type Step = { key: number; kind: "you" | "agent" | "run" | "note" | "edits"; files?: Edit[]; text?: string; tool?: string; title?: string; body?: string; output?: string };

const describe = (c: { name: string; input: Record<string, unknown> }) => {
  const i = c.input, tool = c.name;
  if (tool.startsWith("browser_")) return { tool, title: "Browser " + tool.slice(8), body: Object.values(i).join(" ") };
  if (tool === "search_context") return { tool, title: "Searched context", body: String(i.query ?? "") };
  if (tool === "read_context") return { tool, title: "Read context item", body: `${i.item}${i.start && i.start !== "0" ? ` from character ${i.start}` : ""}` };
  if (typeof i.command === "string") return { tool, title: tool === "run_command" ? "Ran" : tool.replace(/_/g, " "), body: i.command };
  if (typeof i.path === "string") return { tool, title: tool === "read_file" ? "Read" : tool === "write_file" ? "Wrote" : tool.replace(/_/g, " "), body: i.path };
  return { tool, title: tool.replace(/_/g, " "), body: JSON.stringify(i) };
};

// The Event log is long and technical; the page shows what a person would want to follow.
export function steps(events: Ev[]): Step[] {
  const outputs = new Map<string, string>();
  for (const e of events) if (e.type === "tool_result") outputs.set(e.id as string, e.output ?? "");
  const out: Step[] = [];
  const open = new Map<string, Edit>(); // the latest edit of each file, which a decision settles
  events.forEach((e, key) => {
    const note = (text: string) => out.push({ key, kind: "note", text });
    if (e.type === "source") note(`Reading ${e.repo ? `${e.repo}, ` : ""}${e.branch} at ${String(e.commit).slice(0, 7)}${e.stale ? ` — GitHub could not be reached, so this is the copy from ${e.stale}` : ""}`);
    if (e.type === "browser_taken") note("You took over the browser");
    if (e.type === "browser_returned") note("You handed the browser back");
    if (e.type === "message" || e.type === "followup") out.push({ key, kind: "you", text: e.text });
    else if (e.type === "reply") {
      if (e.text) out.push({ key, kind: "agent", text: e.text });
      for (const c of e.tool_calls ?? []) out.push({ key: key + out.length / 1e6, kind: "run", ...describe(c), output: outputs.get(c.id) });
    }
    else if (e.type === "change") {
      const files = (e.files ?? []).map((f) => ({ ...f }));
      files.forEach((f) => open.set(f.path, f));
      out.push({ key, kind: "edits", files });
    }
    else if (e.type === "review" && e.decision === "accept") { const f = open.get(e.path ?? ""); if (f) f.decision = "accepted"; }
    else if (e.type === "reverted") { const f = open.get(e.path ?? ""); if (f) f.decision = "reverted"; }
    else if (e.type === "hand_edits_pushed") note(`Your hand edits were pushed (+${e.added} −${e.removed}), untested`);
    else if (e.type === "approval_requested") note(`Waiting for approval: ${e.command ?? ""}`);
    else if (e.type === "approval") note(e.allow ? "Approved" : "Rejected");
    else if (e.type === "provider_switched") note(`Switched to ${e.name}`);
    else if (e.type === "stop_requested") note("Stop requested");
    else if (e.type === "comments") note(`${(e.items as unknown[]).length} comments on the pull request passed to the agent${e.skipped ? `, ${e.skipped} not (bots, or people without write access to a public repository)` : ""}`);
    else if (e.type === "base_moved") note("The repository changed meanwhile: starting again from its latest code");
    else if (e.type === "renewed") note(`The earlier pull request was ${e.state === "merged" ? "merged" : "closed"}: working from the latest code on a new branch`);
    else if (e.type === "summary") note(e.before ? `Context compacted: about ${compact(e.before as number)} to ${compact(e.after as number)} tokens` : "Context compacted");
    else if (e.type === "pruned" && e.enough) note(`Context compacted without a summary: about ${compact(e.before as number)} to ${compact(e.after as number)} tokens`);
    else if (e.type === "context") note(e.unavailable ? `Context items could not be searched, so the Task goes on without them: ${e.unavailable}`
      : `${(e.passages as unknown[]).length} passages from ${e.items} Context items passed to the agent${e.unready ? `, ${e.unready} more not ready (still indexing, or failed)` : ""}`);
    else if (e.type === "finding_offered") note(`The agent offered a Finding${e.checked ? "" : " (unverified)"}: ${e.claim}`);
    else if (e.type === "context_outdated") note(`Context item “${e.title}” was ${e.change}: the agent was told what it had been given from it is outdated`);
    else if (e.type === "interrupted") note(e.reason ?? "Interrupted");
    else if (e.type === "feedback") note(e.text ?? "");
    else if (e.type === "job") note(`Command ${e.job} moved to the background: ${e.command}`);
    else if (e.type === "job_ended") note(`Background command ${e.job} ${e.status === "done" ? `ended with exit code ${e.exit_code}` : e.status === "lost" ? "was lost with its Sandbox" : "was stopped"}`);
    // an answer, or a reply that changed nothing, is already shown as the agent's words
    else if (e.type === "finished" && e.reason && !out.some((s) => s.kind === "agent" && s.text === e.reason)) note(e.reason);
  });
  return out;
}

export const Reply = ({ text }: { text: string }) => (
  <div className="prose"><Markdown remarkPlugins={[remarkGfm]} rehypePlugins={[rehypeHighlight]}
    components={{ a: ({ node: _node, ...props }) => <a {...props} target="_blank" rel="noreferrer" /> }}>{text}</Markdown></div>
);

const iconFor = (tool = "") => tool.startsWith("browser_") ? Globe : tool === "read_file" ? FileText : tool.startsWith("write") ? FilePen
  : tool.includes("test") ? FlaskConical : tool.includes("command") ? SquareTerminal : Wrench;

export function Run({ s, running }: { s: Step; running: boolean }) {
  const Icon = running ? LoaderCircle : iconFor(s.tool);
  return (
    <details className="group">
      <summary className="flex cursor-pointer list-none items-center gap-2 rounded-md py-0.5 text-[13px] text-dim hover:text-ink [&::-webkit-details-marker]:hidden">
        <Icon size={14} className={`shrink-0 ${running ? "animate-spin text-accent" : "text-faint"}`} aria-hidden />
        <span className="shrink-0">{s.title}</span>
        <span className="min-w-0 truncate font-mono text-xs text-faint">{s.body}</span>
        <ChevronRight size={13} className="shrink-0 text-faint group-open:rotate-90" aria-hidden />
      </summary>
      <div className="mt-1 overflow-hidden rounded-lg border border-line bg-side font-mono text-xs">
        <pre className="max-h-60 overflow-auto px-3 py-2 whitespace-pre-wrap break-words">{s.body}</pre>
        {s.output !== undefined && <pre className="max-h-80 overflow-auto border-t border-line px-3 py-2 whitespace-pre-wrap break-words text-dim">{s.output || "(no output)"}</pre>}
      </div>
    </details>
  );
}

// neighbouring tool steps become one block, so the conversation reads as words with the work folded between them
export function grouped(list: Step[]): (Step | Step[])[] {
  const out: (Step | Step[])[] = [];
  for (const s of list) {
    const last = out[out.length - 1];
    if (s.kind === "run" && Array.isArray(last)) last.push(s);
    else out.push(s.kind === "run" ? [s] : s);
  }
  return out;
}

const WORK: Record<string, [string, string]> = { run_command: ["Ran", "command"], read_file: ["Read", "file"], write_file: ["Wrote", "file"] };

export function Runs({ runs, running }: { runs: Step[]; running: boolean }) {
  if (runs.length === 1) return <Run s={runs[0]} running={running} />;
  const counts = new Map<string, number>();
  for (const s of runs) { const k = s.tool! in WORK ? s.tool! : "other"; counts.set(k, (counts.get(k) ?? 0) + 1); }
  const summary = [...counts].map(([k, n]) => { const [verb, noun] = WORK[k] ?? ["Used", "other tool"]; return `${verb} ${n} ${noun}${n > 1 ? "s" : ""}`; })
    .map((text, i) => i ? text[0].toLowerCase() + text.slice(1) : text).join(", ");
  const now = runs[runs.length - 1], Icon = running ? LoaderCircle : SquareTerminal;
  return (
    <details className="group/all">
      <summary className="flex cursor-pointer list-none items-center gap-2 rounded-md py-0.5 text-[13px] text-dim hover:text-ink [&::-webkit-details-marker]:hidden">
        <Icon size={14} className={`shrink-0 ${running ? "animate-spin text-accent" : "text-faint"}`} aria-hidden />
        <span className="shrink-0">{summary}</span>
        {running && <span className="min-w-0 truncate font-mono text-xs text-faint">{now.body}</span>}
        <ChevronRight size={13} className="shrink-0 text-faint group-open/all:rotate-90" aria-hidden />
      </summary>
      <div className="ml-[7px] mt-1 flex flex-col gap-1 border-l border-line pl-3">
        {runs.map((s) => <Run key={s.key} s={s} running={running && s === now} />)}
      </div>
    </details>
  );
}

export function Edits({ s, live, act }: { s: Step; live: boolean; act: (what: string, body: object) => Promise<boolean> }) {
  return (
    <ul className="divide-y divide-line rounded-lg border border-line" aria-label="Edits to review">
      {s.files!.map((f) => (
        <li key={f.path} className="flex flex-wrap items-center gap-x-3 gap-y-1 px-3 py-1.5">
          <FileDiff size={14} className="shrink-0 text-faint" aria-hidden />
          <span className="min-w-0 flex-1 truncate font-mono text-xs">{f.path}</span>
          <span className="text-xs text-faint">{f.status}{f.by === "command" ? " by a command" : ""}</span>
          <span className="text-xs tabular-nums"><span className="text-ok">+{f.added}</span> <span className="text-bad">−{f.removed}</span></span>
          {f.decision ? <span className="text-xs text-dim">{f.decision === "accepted" ? "Accepted" : "Reverted"}</span>
            : live && <span className="flex gap-1.5">
              <Button className="h-6 px-2 text-xs" onClick={() => act("review", { path: f.path, decision: "accept" })}>Accept</Button>
              <Button className="h-6 px-2 text-xs" onClick={() => act("review", { path: f.path, decision: "reject" })}>Reject</Button>
            </span>}
        </li>))}
    </ul>
  );
}
