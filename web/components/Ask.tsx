"use client";
import { ago, line, title, Task } from "@/lib/api";
import Composer from "./Composer";

export default function Ask({ tasks }: { tasks: Task[] }) {
  const asked = tasks.filter((t) => t.kind === "ask").sort((a, b) => b.created - a.created);
  return (
    <div className="h-full overflow-y-auto">
      <div className="mx-auto flex min-h-full max-w-2xl flex-col justify-center gap-10 px-5 py-12">
        <Composer ask heading="What questions do you have?" placeholder="Ask about how a repository works. Nothing is changed and no pull request is opened." />
        {asked.length > 0 && (
          <section aria-labelledby="past"><h2 id="past" className="mb-2 text-xs text-faint">Earlier questions</h2>
            <ul>{asked.slice(0, 8).map((t) => (
              <li key={t.id}><a href={`#/tasks/${t.id}`} className="flex items-baseline justify-between gap-4 rounded-lg px-3 py-2 hover:bg-surface">
                <span className="truncate">{title(t)}</span><span className="shrink-0 text-xs text-faint">{t.repo} · {line(t).text} · {ago(t.created)}</span></a></li>))}</ul>
          </section>)}
      </div>
    </div>
  );
}
