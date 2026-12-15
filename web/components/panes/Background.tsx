"use client";
import { useEffect, useState } from "react";
import { Square } from "lucide-react";
import { call, LIVE } from "@/lib/api";
import { Button, Problem } from "../bits";
import { useLive } from "./context";

type Job = { job: number; command: string; status: "running" | "done" | "stopped" | "lost"; exit_code: number | null; output: string };

function state(j: Job) {
  if (j.status === "running") return { text: "Running", tone: "text-accent" };
  if (j.status === "stopped") return { text: "Stopped", tone: "text-faint" };
  if (j.status === "lost") return { text: "Lost with its Sandbox", tone: "text-faint" };
  return j.exit_code === 0 ? { text: "Done", tone: "text-ok" } : { text: `Failed (exit ${j.exit_code})`, tone: "text-bad" };
}

export default function Background() {
  const { task } = useLive();
  const [jobs, setJobs] = useState<Job[] | null>(null), [error, setError] = useState("");
  const live = LIVE.includes(task.status);
  useEffect(() => {
    const load = () => call<Job[]>("GET", `/api/tasks/${task.id}/jobs`).then(setJobs).catch(() => {});
    load();
    const timer = setInterval(load, 1500);
    return () => clearInterval(timer);
  }, [task.id]);

  if (!jobs) return <p className="p-4 text-faint">Loading…</p>;
  if (!jobs.length) return <p className="p-6 text-center text-dim">No background commands. A command that takes more than 30 seconds appears here, and the agent carries on meanwhile.</p>;
  return (
    <div className="h-full overflow-auto p-3">
      <Problem text={error} />
      <ul className="flex flex-col gap-2" aria-label="Background commands">
        {jobs.map((j) => {
          const s = state(j), running = j.status === "running";
          return (
            <li key={j.job} className="overflow-hidden rounded-lg border border-line bg-side">
              <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1 px-3 py-2">
                <p className="w-full font-mono text-xs whitespace-pre-wrap break-words">{j.command}</p>
                <p className={`text-xs ${s.tone}`}>{s.text}</p>
                {running && live && task.mine && (
                  <Button className="h-7 shrink-0 text-xs" aria-label={`Stop command ${j.job}`} onClick={async () => {
                    setError("");
                    try { await call("POST", `/api/tasks/${task.id}/jobs`, { stop: j.job }); } catch (e) { setError((e as Error).message); }
                  }}><Square size={11} className="mr-1.5 inline" aria-hidden />Stop</Button>)}
              </div>
              <details open={running}>
                <summary className="cursor-pointer border-t border-line px-3 py-1 text-xs text-faint hover:text-ink">Output</summary>
                {/* column-reverse keeps the newest lines in view as output grows */}
                <div className="flex max-h-60 flex-col-reverse overflow-auto">
                  <pre className="px-3 py-2 font-mono text-xs whitespace-pre-wrap break-words text-dim">{j.output || "(no output yet)"}</pre>
                </div>
              </details>
            </li>);
        })}
      </ul>
    </div>
  );
}
