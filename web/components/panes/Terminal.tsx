"use client";
import { useEffect, useRef, useState } from "react";
import { Terminal as XTerm } from "@xterm/xterm";
import { FitAddon } from "@xterm/addon-fit";
import "@xterm/xterm/css/xterm.css";
import { Button } from "../bits";
import { useLive } from "./context";

export default function Terminal() {
  const { task } = useLive();
  const host = useRef<HTMLDivElement>(null);
  const [round, setRound] = useState(0), [closed, setClosed] = useState(false);
  useEffect(() => {
    setClosed(false);
    const term = new XTerm({ fontSize: 12.5, fontFamily: 'ui-monospace, "SF Mono", Menlo, monospace', cursorBlink: true,
      theme: { background: "#1f1e1d", foreground: "#f0eee6", cursor: "#d97757" } });
    const fit = new FitAddon();
    term.loadAddon(fit);
    term.open(host.current!);
    const socket = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/terminal/${task.id}/ws`);
    socket.binaryType = "arraybuffer";
    const send = (message: object) => { if (socket.readyState === WebSocket.OPEN) socket.send(JSON.stringify(message)); };
    const size = () => { if (!host.current?.clientHeight) return; fit.fit(); send({ resize: [term.cols, term.rows] }); };
    socket.onopen = size;
    socket.onmessage = (m) => term.write(new Uint8Array(m.data));
    socket.onclose = () => setClosed(true);
    const typed = term.onData((data) => send({ in: data }));
    const watch = new ResizeObserver(size);
    watch.observe(host.current!);
    return () => { watch.disconnect(); typed.dispose(); socket.onclose = null; socket.close(); term.dispose(); };
  }, [task.id, round]);
  return (
    <div className="flex h-full flex-col bg-side">
      {closed && <div role="status" className="flex items-center justify-between gap-3 border-b border-line px-3 py-1.5 text-xs text-dim">The shell has closed.<Button className="h-7 text-xs" onClick={() => setRound(round + 1)}>Reconnect</Button></div>}
      <div className="min-h-0 flex-1 p-2"><div ref={host} className="h-full overflow-hidden" /></div>
    </div>
  );
}
