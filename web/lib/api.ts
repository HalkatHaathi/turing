export type Task = {
  id: string; repo: string; request: string; creator?: string; status: string; reason?: string;
  mode?: "review" | "auto"; editor?: boolean; watch?: boolean; browser?: "agent" | "person" | null; pull_request?: string; draft_available?: boolean; provider?: string;
  pending_approval?: { id: string; command: string; reason: string } | null;
};
export type Ev = { type: string; text?: string; output?: string; reason?: string; command?: string; status?: string;
  name?: string; path?: string; decision?: string; files?: Edit[]; tool_calls?: { id: string; name: string; input: Record<string, unknown> }[]; [k: string]: unknown };
export type Edit = { path: string; status: string; added: number; removed: number; by: string; decision?: string };
export type Provider = { name: string; format: string; model: string };

export async function call<T = unknown>(method: string, path: string, body?: unknown): Promise<T> {
  const response = await fetch(path, {
    method, headers: body ? { "Content-Type": "application/json" } : {}, body: body ? JSON.stringify(body) : undefined,
  });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || String(response.status));
  return data as T;
}

export const LIVE = ["queued", "running"];
export const label = (s: string) => ({ pull_request_opened: "Pull request opened", queued: "Queued", running: "Running",
  paused: "Paused", stopped: "Stopped", failed: "Failed" } as Record<string, string>)[s] ?? s.replace(/_/g, " ");
