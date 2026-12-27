"use client";
import { useEffect, useMemo, useState } from "react";
import { ArrowDownUp, BookOpen, ChartNoAxesColumn, CalendarClock, CircleAlert, CircleDashed, CircleCheck, CircleX, Folder, GitPullRequest, LoaderCircle, Menu, MessageCircleQuestion, Pin, Plug, Plus, UserPlus, Search, Settings as Gear, SquareTerminal, Trash2, X } from "lucide-react";
import { call, line, title, Project, Task } from "@/lib/api";
import { toneText } from "./bits";
import Home from "./Home";
import Ask from "./Ask";
import Review from "./Review";
import Automations from "./Automations";
import Context from "./Context";
import { ConnectorsPage } from "./Connectors";
import TaskView from "./TaskView";
import { NewProject, ProjectPage } from "./Projects";
import Settings from "./Settings";
import InvitesPage from "./Invites";
import HostInsightsPage from "./HostInsights";

// One page, routed by the hash, so the Python server only has to serve index.html.
const route = () => (typeof location === "undefined" ? "/" : location.hash.slice(1) || "/");
const stored = <T,>(key: string, fallback: T): T => { try { return JSON.parse(localStorage.getItem(key) ?? "") as T; } catch { return fallback; } };

const STATUS = { live: LoaderCircle, warn: CircleAlert, ok: CircleCheck, bad: CircleX, dim: CircleDashed };

const NAV = [
  { href: "#/", label: "Tasks", icon: SquareTerminal, match: (p: string) => p === "/" || p.startsWith("/tasks/") },
  { href: "#/ask", label: "Ask", icon: MessageCircleQuestion, match: (p: string) => p === "/ask" },
  { href: "#/review", label: "Review", icon: GitPullRequest, match: (p: string) => p === "/review" },
  { href: "#/automations", label: "Automations", icon: CalendarClock, match: (p: string) => p === "/automations" },
  { href: "#/connectors", label: "Connectors", icon: Plug, match: (p: string) => p === "/connectors" },
  { href: "#/invites", label: "Invites", icon: UserPlus, match: (p: string) => p === "/invites" },
];
// only an Admin is shown this one
const HOST = { href: "#/host", label: "Host insights", icon: ChartNoAxesColumn, match: (p: string) => p === "/host" };

export default function Shell() {
  const [path, setPath] = useState("/");
  const [tasks, setTasks] = useState<Task[] | null>(null);
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState(""), [searching, setSearching] = useState(false);
  const [sort, setSort] = useState<"created" | "updated">("updated"), [sorting, setSorting] = useState(false);
  const [pinned, setPinned] = useState<string[]>([]), [seen, setSeen] = useState<Record<string, number>>({});
  const [me, setMe] = useState(""), [admin, setAdmin] = useState(false);
  const [projects, setProjects] = useState<Project[]>([]);

  useEffect(() => {
    const old = location.pathname.match(/^\/tasks\/([^/]+)$/); // links printed by the command line
    if (old) location.replace("/#/tasks/" + old[1]);
    setPinned(stored("pinned", [])); setSeen(stored("seen", {}));
    const sync = () => { setPath(route()); setOpen(false); };
    sync();
    addEventListener("hashchange", sync);
    return () => removeEventListener("hashchange", sync);
  }, []);

  useEffect(() => { call<{ person: string; admin: boolean }>("GET", "/api/me").then((m) => { setMe(m.person); setAdmin(m.admin); }).catch(() => {}); }, []);

  useEffect(() => {
    const load = () => {
      call<Task[]>("GET", "/api/tasks").then((all) => setTasks(all.filter((t) => !t.deleted))).catch(() => {});
      call<Project[]>("GET", "/api/projects").then(setProjects).catch(() => {});
    };
    load();
    const timer = setInterval(load, 3000);
    return () => clearInterval(timer);
  }, []);

  const id = path.match(/^\/tasks\/([^/]+)$/)?.[1];
  const viewing = tasks?.find((t) => t.id === id);
  useEffect(() => { // what you are looking at is read
    if (!viewing || seen[viewing.id] >= viewing.updated) return;
    const next = { ...seen, [viewing.id]: viewing.updated };
    setSeen(next); localStorage.setItem("seen", JSON.stringify(next));
  }, [viewing, seen]);

  const pin = (taskId: string) => {
    const next = pinned.includes(taskId) ? pinned.filter((p) => p !== taskId) : [...pinned, taskId];
    setPinned(next); localStorage.setItem("pinned", JSON.stringify(next));
  };

  const remove = async (taskId: string) => {
    try { await call("POST", `/api/tasks/${taskId}/delete`, {}); } catch (e) { return alert((e as Error).message); }
    setTasks((all) => all?.filter((t) => t.id !== taskId) ?? null);
    if (taskId === id) location.hash = "/";
  };

  const shown = useMemo(() => {
    const q = query.trim().toLowerCase();
    return (tasks ?? []).filter((t) => !q || `${t.request} ${t.repo}`.toLowerCase().includes(q))
      .sort((a, b) => b[sort] - a[sort]);
  }, [tasks, query, sort]);

  const row = (t: Task) => {
    const l = line(t);
    const Icon = t.pull_requests.length && l.tone === "ok" ? GitPullRequest : STATUS[l.tone];
    const unread = t.id !== id && (seen[t.id] ?? 0) < t.updated;
    return (
      <li key={t.id} className="group relative">
        <a href={`#/tasks/${t.id}`} aria-current={t.id === id ? "page" : undefined}
          className={`block rounded-lg px-3 py-1.5 pr-14 ${t.id === id ? "bg-raised" : "hover:bg-raised/60"}`}>
          <span className={`block truncate ${t.id === id ? "text-ink" : "text-ink/90"}`}>{t.kind === "ask" ? "Ask: " : ""}{title(t)}</span>
          <span className={`flex items-center gap-1.5 truncate text-xs ${toneText[l.tone]}`}><Icon size={12} className={`shrink-0 ${l.tone === "live" ? "animate-spin" : ""}`} aria-hidden />{l.text}</span>
        </a>
        {unread && <span aria-label="New activity" className="absolute right-3 top-3 size-1.5 rounded-full bg-ink group-hover:hidden" />}
        <button aria-label={pinned.includes(t.id) ? "Unpin" : "Pin"} aria-pressed={pinned.includes(t.id)} onClick={() => pin(t.id)}
          className={`absolute right-7 top-2 hidden rounded-md p-1 text-faint hover:text-ink focus-visible:block group-hover:block ${pinned.includes(t.id) ? "!block text-ink" : ""}`}><Pin size={13} /></button>
        <button aria-label={`Delete ${title(t)}`} title="Move to trash" onClick={() => remove(t.id)}
          className="absolute right-1.5 top-2 hidden rounded-md p-1 text-faint hover:text-bad focus-visible:block group-hover:block"><Trash2 size={13} /></button>
      </li>);
  };
  const pinnedRows = shown.filter((t) => pinned.includes(t.id)), rest = shown.filter((t) => !pinned.includes(t.id));
  // by primary repository, in the order of each one's first Task as sorted above
  const groups = [...new Set(rest.map((t) => t.repo))].map((repo) => ({ repo, tasks: rest.filter((t) => t.repo === repo) }));
  const head = "flex items-center justify-between px-3 pb-1 pt-4 text-xs text-faint";
  const icon = "rounded-md p-1.5 text-faint hover:bg-raised hover:text-ink";

  const nav = (
    <nav className="flex h-full min-h-0 flex-col p-3" aria-label="Main">
      <div className="mb-3 flex items-center gap-2.5 px-1">
        <span className="flex-1 font-name text-[26px] leading-none tracking-tight">Turing</span>
        <a href="#/" aria-label="New task" className={icon}><Plus size={16} /></a>
      </div>
      <ul className="flex flex-col gap-0.5">
        {(admin ? [...NAV, HOST] : NAV).map((n) => (
          <li key={n.label}><a href={n.href} aria-current={n.match(path) ? "page" : undefined}
            className={`flex items-center gap-2.5 rounded-lg px-3 py-2 ${n.match(path) ? "bg-raised text-ink" : "text-dim hover:bg-raised/60 hover:text-ink"}`}>
            <n.icon size={16} aria-hidden />{n.label}</a></li>))}
      </ul>

      <div className={head}>
        <span>Projects</span>
        <a href="#/projects/new" aria-label="New project" className={icon}><Plus size={14} /></a>
      </div>
      <ul className="max-h-40 shrink-0 overflow-y-auto">
        {projects.filter((p) => !p.archived || path === `/projects/${p.id}`).map((p) => (
          <li key={p.id}><a href={`#/projects/${p.id}`} aria-current={path === `/projects/${p.id}` ? "page" : undefined} title={p.goal}
            className={`block truncate rounded-lg px-3 py-1.5 ${path === `/projects/${p.id}` ? "bg-raised text-ink" : "text-ink/90 hover:bg-raised/60"}`}>{p.goal.split("\n")[0]}</a></li>))}
      </ul>

      <div className={head}>
        <span>Recent</span>
        <span className="flex items-center gap-0.5">
          <button aria-label="Search tasks" aria-pressed={searching} onClick={() => { setSearching(!searching); setQuery(""); }} className={icon}><Search size={14} /></button>
          <span className="relative">
            <button aria-label="Sort tasks" aria-expanded={sorting} onClick={() => setSorting(!sorting)} className={icon}><ArrowDownUp size={14} /></button>
            {sorting && (
              <div role="menu" className="absolute right-0 top-8 z-10 w-44 rounded-xl border border-line bg-raised p-1.5 shadow-lg">
                <p className="px-2.5 pb-1 pt-1 text-xs text-faint">Sort by</p>
                {([["created", "Created time"], ["updated", "Last updated"]] as const).map(([k, name]) => (
                  <button key={k} role="menuitemradio" aria-checked={sort === k} onClick={() => { setSort(k); setSorting(false); }}
                    className="flex w-full items-center justify-between rounded-lg px-2.5 py-1.5 text-left text-ink hover:bg-line">{name}{sort === k && <span aria-hidden className="size-1.5 rounded-full bg-ink" />}</button>))}
              </div>)}
          </span>
        </span>
      </div>
      {searching && (
        <div className="relative mb-1 px-1">
          <input autoFocus aria-label="Search tasks" value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search tasks"
            className="h-8 w-full rounded-lg bg-ground px-3 pr-8 text-ink outline-none placeholder:text-faint" />
          {query && <button aria-label="Clear search" onClick={() => setQuery("")} className="absolute right-2.5 top-1.5 text-faint hover:text-ink"><X size={14} /></button>}
        </div>)}

      <div className="-mx-1 min-h-0 flex-1 overflow-y-auto px-1">
        {tasks === null ? <p className="px-3 py-2 text-faint">Loading…</p>
          : shown.length === 0 ? <p className="px-3 py-2 text-faint">{query ? "No tasks match." : "No tasks yet. Describe one on the home page."}</p>
          : <>
            {pinnedRows.length > 0 && <><p className="px-3 pb-1 pt-1 text-xs text-faint">Pinned</p><ul>{pinnedRows.map(row)}</ul></>}
            {groups.map((g) => (
              <details key={g.repo} open className="mt-1">
                <summary title={g.repo} className="flex cursor-pointer list-none items-center gap-1.5 rounded-md px-3 py-1 text-xs text-faint hover:text-ink [&::-webkit-details-marker]:hidden">
                  <Folder size={12} className="shrink-0" aria-hidden /><span className="min-w-0 flex-1 truncate">{g.repo}</span><span className="tabular-nums">{g.tasks.length}</span>
                  {g.tasks.length > 1 && <a href={`#/context/${g.repo}`} aria-label={`Memory for ${g.repo}`} title="Memory shared by these Tasks" onClick={(e) => e.stopPropagation()} className="rounded p-0.5 hover:bg-raised hover:text-ink"><BookOpen size={12} aria-hidden /></a>}
                </summary>
                <ul>{g.tasks.map(row)}</ul>
              </details>))}
          </>}
      </div>
      <a href="#/settings" aria-current={path === "/settings" ? "page" : undefined}
        className={`mt-2 flex items-center gap-2.5 rounded-lg px-3 py-2 ${path === "/settings" ? "bg-raised text-ink" : "text-dim hover:bg-raised/60 hover:text-ink"}`}><Gear size={16} aria-hidden />Settings</a>
      {me && <form method="post" action="/auth/logout" className="mt-1 flex items-center justify-between px-3 py-1 text-xs text-dim">
        <span className="truncate" title="Signed in with GitHub">{me}</span>
        <button className="rounded px-1.5 py-0.5 hover:bg-raised/60 hover:text-ink">Sign out</button>
      </form>}
    </nav>
  );

  return (
    <div className="grid h-dvh grid-rows-[auto_1fr] md:grid-cols-[260px_1fr] md:grid-rows-1">
      <header className="flex h-12 items-center gap-3 border-b border-line px-3 md:hidden">
        <button aria-label="Menu" aria-expanded={open} onClick={() => setOpen(!open)} className="rounded-lg p-2 text-dim hover:text-ink"><Menu size={18} /></button>
        <span className="font-name text-2xl leading-none">Turing</span>
      </header>
      <aside className={`${open ? "block" : "hidden"} min-h-0 bg-side md:block md:border-r md:border-line`}>{nav}</aside>
      <main className={`${open ? "hidden" : ""} min-h-0 min-w-0 md:block`}>
        {id ? <TaskView key={id} id={id} />
          : path === "/projects/new" ? <NewProject />
          : path.startsWith("/projects/") ? <ProjectPage key={path} id={path.slice(10)} />
          : path === "/settings" ? <Settings />
          : path === "/ask" ? <Ask tasks={tasks ?? []} />
          : path === "/review" ? <Review tasks={tasks ?? []} />
          : path === "/automations" ? <Automations />
          : path === "/invites" ? <InvitesPage />
          : path === "/host" && admin ? <HostInsightsPage />
          : path === "/connectors" ? <ConnectorsPage repos={[...new Set((tasks ?? []).map((t) => t.repo))]} />
          : path.startsWith("/context/") ? <Context key={path} repo={decodeURIComponent(path.slice(9))} />
          : <Home tasks={tasks} />}
      </main>
    </div>
  );
}
