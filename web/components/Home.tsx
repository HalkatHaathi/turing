"use client";
import { useEffect, useState } from "react";
import { Check } from "lucide-react";
import { call, Automation, Provider, Task } from "@/lib/api";
import Composer from "./Composer";

// "Get started" is worked out from what exists, so it can never claim something that has not happened.
export default function Home({ tasks }: { tasks: Task[] | null }) {
  const [providers, setProviders] = useState<Provider[] | null>(null), [autos, setAutos] = useState<Automation[] | null>(null);
  useEffect(() => {
    call<Provider[]>("GET", "/api/providers").then(setProviders).catch(() => setProviders([]));
    call<Automation[]>("GET", "/api/automations").then(setAutos).catch(() => setAutos([]));
  }, []);
  const steps = [
    { name: "Add a model provider", href: "#/settings", done: !!providers?.length },
    { name: "Start your first session", href: "#/", done: !!tasks?.some((t) => t.kind === "task") },
    { name: "Get a pull request", href: "#/review", done: !!tasks?.some((t) => t.pull_request) },
    { name: "Ask about a codebase", href: "#/ask", done: !!tasks?.some((t) => t.kind === "ask") },
    { name: "Schedule an automation", href: "#/automations", done: !!autos?.length },
  ];
  const left = steps.filter((s) => !s.done).length;
  const ready = providers !== null && tasks !== null && autos !== null;

  return (
    <div className="h-full overflow-y-auto">
      <div className="mx-auto flex min-h-full max-w-2xl flex-col justify-center gap-10 px-5 py-12">
        <Composer heading="What should the agent work on?" placeholder="Ask the agent to build a feature, fix a bug, or work on your code" />
        {ready && left > 0 && (
          <section aria-labelledby="start" className="rounded-2xl bg-surface p-5">
            <div className="mb-3 flex items-baseline justify-between"><h2 id="start" className="font-medium">Get started</h2><span className="text-xs text-faint tabular-nums">{steps.length - left} of {steps.length}</span></div>
            <div className="mb-4 h-1 overflow-hidden rounded-full bg-line"><div className="h-full bg-ok" style={{ width: `${((steps.length - left) / steps.length) * 100}%` }} /></div>
            <ul>{steps.map((s) => (
              <li key={s.name}><a href={s.href} className={`flex items-center gap-3 rounded-lg px-1 py-2 hover:bg-raised ${s.done ? "text-faint" : "text-ink"}`}>
                <span aria-hidden className={`grid size-5 place-items-center rounded-full ring-1 ${s.done ? "bg-ok text-ground ring-ok" : "ring-line"}`}>{s.done && <Check size={12} />}</span>
                <span className={s.done ? "line-through" : ""}>{s.name}</span></a></li>))}</ul>
          </section>)}
      </div>
    </div>
  );
}
