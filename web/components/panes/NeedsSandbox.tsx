"use client";
import { useState } from "react";
import { Box } from "lucide-react";
import { LIVE } from "@/lib/api";
import { Button } from "../bits";
import { useLive } from "./context";

// Files, editor, terminal and browser all live in the Sandbox; this stands in for them when there is none to use.
export default function NeedsSandbox({ children }: { children: React.ReactNode }) {
  const { task, startSandbox } = useLive();
  const [busy, setBusy] = useState(false);
  if (task.editor) return <>{children}</>;
  const working = LIVE.includes(task.status);
  return (
    <div className="flex h-full flex-col items-center justify-center gap-3 overflow-auto p-6 text-center text-dim">
      <Box size={22} className="text-faint" aria-hidden />
      {!task.mine ? <p>Only the person who created this Task can use its Sandbox.</p>
        : working ? <p>The Sandbox is starting.</p>
        : <>
          <p>This Task has no Sandbox in use.</p>
          <p className="max-w-xs text-xs text-faint">A new one gets the Task&apos;s latest code. Installed packages beyond the setup script, running processes and unpushed hand edits do not come back.</p>
          <Button primary disabled={busy} onClick={async () => { setBusy(true); await startSandbox(); setBusy(false); }}>{busy ? "Starting…" : "Start Sandbox"}</Button>
        </>}
    </div>
  );
}
