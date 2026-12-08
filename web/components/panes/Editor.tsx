"use client";
import { useEffect, useRef } from "react";
import { basicSetup, EditorView } from "codemirror";
import { Compartment, Prec } from "@codemirror/state";
import { keymap } from "@codemirror/view";
import { LanguageDescription } from "@codemirror/language";
import { languages } from "@codemirror/language-data";
import { oneDark } from "@codemirror/theme-one-dark";
import { ExternalLink, Save, X } from "lucide-react";
import { Button } from "../bits";
import { useLive } from "./context";

function Code({ path, text, onChange, onSave }: { path: string; text: string; onChange: (t: string) => void; onSave: () => void }) {
  const host = useRef<HTMLDivElement>(null), view = useRef<EditorView | null>(null);
  const latest = useRef({ onChange, onSave });
  latest.current = { onChange, onSave };
  useEffect(() => {
    const language = new Compartment();
    const made = new EditorView({
      parent: host.current!, doc: text,
      extensions: [
        Prec.highest(keymap.of([{ key: "Mod-s", run: () => { latest.current.onSave(); return true; } }])),
        basicSetup, oneDark, language.of([]), EditorView.contentAttributes.of({ "aria-label": path }),
        EditorView.updateListener.of((u) => { if (u.docChanged) latest.current.onChange(u.state.doc.toString()); }),
      ],
    });
    view.current = made;
    let gone = false;
    LanguageDescription.matchFilename(languages, path.split("/").pop()!)?.load()
      .then((support) => { if (!gone) made.dispatch({ effects: language.reconfigure(support) }); }).catch(() => {});
    return () => { gone = true; made.destroy(); };
  }, [path]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { // reloaded from the Sandbox
    const v = view.current;
    if (v && v.state.doc.toString() !== text) v.dispatch({ changes: { from: 0, to: v.state.doc.length, insert: text } });
  }, [text]);
  return <div ref={host} className="min-h-0 flex-1 overflow-hidden" />;
}

export default function Editor() {
  const { task, files, active, setActive, closeFile, edit, save, reload } = useLive();
  const file = files.find((f) => f.path === active);
  return (
    <div className="flex h-full flex-col">
      <div className="flex items-center gap-1 border-b border-line bg-side px-1">
        <div className="flex min-w-0 flex-1 overflow-x-auto" role="tablist" aria-label="Open files">
          {files.map((f) => (
            <span key={f.path} className={`flex shrink-0 items-center gap-1 border-b-2 px-2 py-1 text-[12.5px] ${f.path === active ? "border-accent text-ink" : "border-transparent text-faint"}`}>
              <button role="tab" aria-selected={f.path === active} title={f.path} onClick={() => setActive(f.path)}>{f.path.split("/").pop()}{f.text !== f.saved ? " •" : ""}</button>
              <button aria-label={`Close ${f.path}`} onClick={() => closeFile(f.path)} className="rounded p-0.5 hover:bg-raised"><X size={12} /></button>
            </span>))}
        </div>
        {file && !file.note && <button aria-label="Save" title="Save (⌘S)" disabled={file.text === file.saved} onClick={() => save(file.path)} className="rounded p-1.5 text-dim hover:bg-raised disabled:opacity-30"><Save size={14} /></button>}
        {task.editor && <a href={`/editor/${task.id}/`} target="_blank" rel="noreferrer" className="flex shrink-0 items-center gap-1 rounded px-2 py-1 text-xs text-dim hover:bg-raised"><ExternalLink size={12} aria-hidden />VS Code</a>}
      </div>
      {file?.error && (
        <div role="alert" className="flex items-center gap-3 border-b border-line bg-surface px-3 py-2 text-xs text-warn">
          <span className="min-w-0 flex-1">{file.error}</span>
          <Button className="h-7 text-xs" onClick={() => reload(file.path)}>Discard mine and reload</Button>
        </div>)}
      {!file ? <p className="p-6 text-dim">Pick a file in the Files pane.</p>
        : file.note ? <p className="p-6 text-dim">{file.note}</p>
        : <Code key={file.path} path={file.path} text={file.text} onChange={(t) => edit(file.path, t)} onSave={() => save(file.path)} />}
    </div>
  );
}
