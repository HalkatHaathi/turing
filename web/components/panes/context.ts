import { createContext, useContext } from "react";
import type { Task } from "@/lib/api";

export type OpenFile = { path: string; text: string; saved: string; version: string; note?: string; error?: string; crlf?: boolean };
export type Live = {
  task: Task;
  files: OpenFile[];
  active: string;
  openFile: (path: string) => void;
  setActive: (path: string) => void;
  closeFile: (path: string) => void;
  edit: (path: string, text: string) => void;
  save: (path: string) => void;
  reload: (path: string) => void;
  startSandbox: () => Promise<void>;
  takeOver: (take: boolean) => void;
};
export const LiveContext = createContext<Live | null>(null);
export const useLive = () => useContext(LiveContext)!;
export const PANES = { files: "Files", editor: "Editor", terminal: "Terminal", browser: "Browser", changes: "Changes", branches: "Branches", background: "Background", context: "Context", insights: "Insights" } as const;
export type PaneId = keyof typeof PANES;
