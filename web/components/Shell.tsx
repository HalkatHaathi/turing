"use client";
import { useEffect, useState } from "react";
import { Menu, Plus, Settings as Gear } from "lucide-react";
import { call, Task } from "@/lib/api";
import { Dot } from "./bits";
import NewTask from "./NewTask";
import TaskView from "./TaskView";
import Settings from "./Settings";

// One page, routed by the hash, so the Python server only has to serve index.html.
const route = () => (typeof location === "undefined" ? "/" : location.hash.slice(1) || "/");

export default function Shell() {
  const [path, setPath] = useState("/");
  const [tasks, setTasks] = useState<Task[] | null>(null);
  const [open, setOpen] = useState(false);

  useEffect(() => {
    const old = location.pathname.match(/^\/tasks\/([^/]+)$/); // links printed by the command line
    if (old) location.replace("/#/tasks/" + old[1]);
    const sync = () => { setPath(route()); setOpen(false); };
    sync();
    addEventListener("hashchange", sync);
    return () => removeEventListener("hashchange", sync);
  }, []);

  useEffect(() => {
    const load = () => call<Task[]>("GET", "/api/tasks").then((t) => setTasks(t.reverse())).catch(() => {});
    load();
    const timer = setInterval(load, 3000);
    return () => clearInterval(timer);
  }, []);

  const id = path.match(/^\/tasks\/([^/]+)$/)?.[1];
  const link = (href: string, active: boolean) => `flex items-center gap-2.5 rounded-lg px-3 py-2 ${active ? "bg-raised text-ink" : "text-dim hover:text-ink"}`;

  const nav = (
    <nav className="flex h-full flex-col gap-1 p-3" aria-label="Tasks">
      <a href="#/" className="mb-2 flex h-9 items-center justify-center gap-2 rounded-full bg-ink text-sm font-medium text-ground hover:bg-white">
        <Plus size={16} aria-hidden />New task
      </a>
      <p className="px-3 pb-1 pt-3 text-xs text-faint">Tasks</p>
      <div className="-mx-1 min-h-0 flex-1 overflow-y-auto px-1">
        {tasks === null ? <p className="px-3 py-2 text-faint">Loading…</p>
          : tasks.length === 0 ? <p className="px-3 py-2 text-faint">No tasks yet. Start one above.</p>
          : tasks.map((t) => (
            <a key={t.id} href={`#/tasks/${t.id}`} aria-current={t.id === id ? "page" : undefined} className={`${link("", t.id === id)} items-start`}>
              <span className="mt-1.5"><Dot status={t.status} /></span>
              <span className="min-w-0">
                <span className="block truncate">{t.request}</span>
                <span className="block truncate text-xs text-faint">{t.repo}</span>
              </span>
            </a>))}
      </div>
      <a href="#/settings" className={link("", path === "/settings")}><Gear size={16} aria-hidden />Settings</a>
    </nav>
  );

  return (
    <div className="grid h-dvh grid-rows-[auto_1fr] md:grid-cols-[260px_1fr] md:grid-rows-1">
      <header className="flex h-12 items-center gap-3 border-b border-line px-3 md:hidden">
        <button aria-label="Menu" aria-expanded={open} onClick={() => setOpen(!open)} className="rounded-lg p-2 text-dim hover:text-ink"><Menu size={18} /></button>
        <span className="font-semibold">Cloud agent</span>
      </header>
      <aside className={`${open ? "block" : "hidden"} min-h-0 bg-surface md:block md:border-r md:border-line`}>
        <div className="hidden h-14 items-center px-6 font-semibold md:flex">Cloud agent</div>
        <div className="h-[calc(100%-3.5rem)] max-md:h-full">{nav}</div>
      </aside>
      <main className={`${open ? "hidden" : ""} min-h-0 min-w-0 md:block`}>
        {id ? <TaskView key={id} id={id} /> : path === "/settings" ? <Settings /> : <NewTask />}
      </main>
    </div>
  );
}
