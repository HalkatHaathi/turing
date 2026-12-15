"use client";
import { useCallback, useEffect, useState } from "react";
import { ChevronDown, ChevronRight, File, FileCode, FileImage, FileJson, FileText, Folder, FolderOpen, RotateCw } from "lucide-react";
import { call } from "@/lib/api";
import { Problem } from "../bits";
import { useLive } from "./context";

type Entry = { name: string; dir: boolean };
const icon = (name: string) => /\.(json|lock)$/.test(name) ? FileJson : /\.(md|txt|rst)$/.test(name) ? FileText
  : /\.(png|jpe?g|gif|svg|webp|ico)$/.test(name) ? FileImage : /\.(py|[jt]sx?|go|rs|rb|java|c|h|cpp|css|html|sh|ya?ml|toml)$/.test(name) ? FileCode : File;

function Dir({ path, depth, round }: { path: string; depth: number; round: number }) {
  const { task, openFile, active } = useLive();
  const [entries, setEntries] = useState<Entry[] | null>(null), [open, setOpen] = useState<Record<string, boolean>>({}), [error, setError] = useState("");
  useEffect(() => {
    call<{ entries: Entry[] }>("GET", `/api/tasks/${task.id}/files?path=${encodeURIComponent(path)}`)
      .then((r) => { setEntries(r.entries); setError(""); }).catch((e) => setError(e.message));
  }, [task.id, path, round]);
  const pad = { paddingLeft: 8 + depth * 12 };
  if (error) return <div style={pad}><Problem text={error} /></div>;
  if (!entries) return <p style={pad} className="py-1 text-xs text-faint">Loading…</p>;
  if (!path && !entries.length) return <p style={pad} className="py-1 text-xs text-faint">No files yet. They appear once the repository is cloned.</p>;
  return (
    <ul>{entries.map((e) => {
      const full = path ? `${path}/${e.name}` : e.name;
      const Icon = e.dir ? (open[e.name] ? FolderOpen : Folder) : icon(e.name);
      return (
        <li key={e.name}>
          <button style={pad} aria-expanded={e.dir ? !!open[e.name] : undefined} aria-current={full === active ? "true" : undefined}
            onClick={() => e.dir ? setOpen({ ...open, [e.name]: !open[e.name] }) : openFile(full)}
            className={`flex w-full items-center gap-1.5 py-[3px] pr-2 text-left text-[13px] hover:bg-surface ${full === active ? "bg-raised text-ink" : "text-dim"}`}>
            <span className="w-3.5 shrink-0 text-faint">{e.dir && (open[e.name] ? <ChevronDown size={13} /> : <ChevronRight size={13} />)}</span>
            <Icon size={14} className={`shrink-0 ${e.dir ? "text-accent" : "text-faint"}`} aria-hidden />
            <span className="truncate">{e.name}</span>
          </button>
          {e.dir && open[e.name] && <Dir path={full} depth={depth + 1} round={round} />}
        </li>);
    })}</ul>
  );
}

export default function Files() {
  const { task } = useLive();
  const [manual, setManual] = useState(0);
  const refresh = useCallback(() => setManual((n) => n + 1), []);
  return (
    <div className="flex h-full flex-col">
      <div className="flex items-center justify-between px-3 py-1.5 text-xs text-faint">
        <span className="truncate">{task.repo.split("/").pop()}</span>
        <button aria-label="Refresh files" onClick={refresh} className="rounded p-1 hover:bg-raised hover:text-ink"><RotateCw size={13} /></button>
      </div>
      <div className="min-h-0 flex-1 overflow-auto pb-3"><Dir path="" depth={0} round={manual + task.updated} /></div>
    </div>
  );
}
