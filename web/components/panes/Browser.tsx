"use client";
import { useEffect, useState } from "react";
import { Hand, Lock, RotateCw } from "lucide-react";
import { call, LIVE } from "@/lib/api";
import { Button } from "../bits";
import { useLive } from "./context";

export default function Browser() {
  const { task, takeOver } = useLive();
  const [address, setAddress] = useState(""), [error, setError] = useState("");
  const live = LIVE.includes(task.status);
  const mine = !live || task.browser === "person";
  useEffect(() => {
    const load = () => { if (!document.hidden) call<{ url: string }>("GET", `/api/tasks/${task.id}/address`).then((r) => setAddress(r.url)).catch(() => {}); };
    load();
    const timer = setInterval(load, 4000);
    return () => clearInterval(timer);
  }, [task.id]);
  return (
    <div className="flex h-full flex-col">
      <div className="flex items-center gap-2 border-b border-line bg-side px-2 py-1">
        <button aria-label="Reload page" title={mine ? "Reload page" : "Take over first"} disabled={!mine}
          onClick={() => call("POST", `/api/tasks/${task.id}/reload`, {}).then(() => setError("")).catch((e) => setError(e.message))}
          className="rounded p-1.5 text-dim hover:bg-raised disabled:opacity-30"><RotateCw size={14} /></button>
        <div className="flex min-w-0 flex-1 items-center gap-1.5 rounded-md bg-surface px-2.5 py-1 text-xs text-dim" aria-label="Address">
          <Lock size={11} className="shrink-0 text-faint" aria-hidden /><span className="truncate">{address || "about:blank"}</span></div>
        {live && <Button className="h-7 text-xs" aria-pressed={task.browser === "person"} onClick={() => takeOver(task.browser !== "person")}><Hand size={12} aria-hidden />{task.browser === "person" ? "Hand back" : "Take over"}</Button>}
      </div>
      {error && <p role="alert" className="px-3 py-1 text-xs text-bad">{error}</p>}
      <iframe key={mine ? "control" : "watch"} title="Browser" src={`/browser/${task.id}/`} className="min-h-0 w-full flex-1 border-0 bg-side"
        onLoad={(e) => { // the viewer is served from this address, so its own side bar can be hidden
          const page = e.currentTarget.contentDocument;
          page?.head.appendChild(Object.assign(page.createElement("style"), { textContent: "#noVNC_control_bar_anchor{display:none!important}" }));
        }} />
    </div>
  );
}
