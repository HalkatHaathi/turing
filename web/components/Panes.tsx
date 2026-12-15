"use client";
import { useEffect, useState } from "react";
import { DockviewReact, themeDark, type DockviewApi } from "dockview-react";
import "dockview-react/dist/styles/dockview.css";
import Diff from "./Diff";
import { PaneId, PANES, useLive } from "./panes/context";
import NeedsSandbox from "./panes/NeedsSandbox";
import Files from "./panes/Files";
import Editor from "./panes/Editor";
import Terminal from "./panes/Terminal";
import Browser from "./panes/Browser";
import ContextPane from "./panes/ContextPane";
import Background from "./panes/Background";
import Branches from "./panes/Branches";
import InsightsPane from "./panes/InsightsPane";

function Changes() {
  const { task } = useLive();
  return <div className="h-full overflow-auto"><Diff id={task.id} version={`${task.updated}`} /></div>;
}

const VIEW: Record<PaneId, () => React.ReactNode> = {
  files: () => <NeedsSandbox><Files /></NeedsSandbox>,
  editor: () => <NeedsSandbox><Editor /></NeedsSandbox>,
  terminal: () => <NeedsSandbox><Terminal /></NeedsSandbox>,
  browser: () => <NeedsSandbox><Browser /></NeedsSandbox>,
  changes: () => <Changes />,
  branches: () => <Branches />,
  context: () => <ContextPane />,
  background: () => <Background />,
  insights: () => <InsightsPane />,
};
const components = Object.fromEntries(Object.entries(VIEW).map(([id, View]) => [id, () => <div className="h-full min-h-0"><View /></div>]));

export function openPane(api: DockviewApi, id: PaneId) {
  const there = api.getPanel(id);
  if (there) return there.api.setActive();
  const others = api.panels.filter((p) => p.id !== "files");
  // the terminal and browser keep their connection while another tab is in front of them
  const panel = { id, component: id, title: PANES[id], ...(id === "terminal" || id === "browser" ? { renderer: "always" as const } : {}) };
  if (id === "files") {
    const added = api.addPanel({ ...panel, ...(api.panels.length ? { position: { direction: "right" } } : {}) });
    setTimeout(() => added.api.setSize({ width: 220 }), 100); // once the docked area has its real width
  }
  else if (!others.length) api.addPanel({ ...panel, ...(api.panels.length ? { position: { direction: "left" } } : {}) });
  else api.addPanel({ ...panel, position: { referencePanel: others[others.length - 1].id,
    direction: new Set(others.map((p) => p.group.id)).size < 2 ? "below" : "within" } });
}

// shortcut: one remembered layout per browser, shared by all Tasks
function Docked({ onReady, onPanes }: { onReady: (api: DockviewApi) => void; onPanes: (open: string[]) => void }) {
  const [api, setApi] = useState<DockviewApi | null>(null);
  useEffect(() => {
    if (!api) return;
    const change = api.onDidLayoutChange(() => {
      localStorage.setItem("layout", JSON.stringify(api.toJSON()));
      onPanes(api.panels.map((p) => p.id));
    });
    return () => change.dispose();
  }, [api, onPanes]);
  return (
    <DockviewReact theme={themeDark} components={components} onReady={({ api }) => {
      try { api.fromJSON(JSON.parse(localStorage.getItem("layout")!)); }
      catch { api.clear(); openPane(api, "changes"); openPane(api, "files"); }
      setApi(api); onReady(api); onPanes(api.panels.map((p) => p.id));
    }} />
  );
}
// a narrow screen shows one Pane at a time instead
export default function Panes({ only, onReady, onPanes }: { only?: PaneId; onReady?: (api: DockviewApi) => void; onPanes?: (open: string[]) => void }) {
  if (only) { const View = VIEW[only]; return <View key={only} />; }
  return <Docked onReady={onReady!} onPanes={onPanes!} />;
}
