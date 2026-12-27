export type Task = { branch: string | null; from_branch: string | null; direct: boolean;
  id: string; repo: string; request: string; creator?: string; status: string; reason?: string;
  mode?: "review" | "auto"; editor?: boolean; watch?: boolean; mine?: boolean; browser?: "agent" | "person" | null; pull_request?: string; draft_available?: boolean; provider?: string;
  pending_approval?: { id: string; command: string; reason: string } | null;
  deleted?: boolean; created: number; updated: number; kind: "task" | "ask"; added: number; removed: number;
  tokens: { input: number; output: number; cached: number; context: number; window: number | null; compactions: number };
  project?: string | null; track?: string | null; waiting?: boolean; needs?: string[]; dropped?: boolean; ready?: string[]; attach: string[]; pull_requests: { repo: string; url: string; added: number; removed: number }[];
};
export type Track = { id: string; repo: string; name: string };
export type Project = { id: string; creator?: string; goal: string; repos: string[]; archived: boolean; mine: boolean };
export type Automation = { id: string; name: string; repo: string; request: string; every_minutes: number; provider?: string; review: boolean; attach: string[] };
export type Ev = { type: string; text?: string; output?: string; reason?: string; command?: string; status?: string;
  name?: string; path?: string; decision?: string; files?: Edit[]; tool_calls?: { id: string; name: string; input: Record<string, unknown> }[]; [k: string]: unknown };
export type Edit = { path: string; status: string; added: number; removed: number; by: string; decision?: string };
export type ContextItem = { id: number; title: string; added_by: string; added_at: number; state: "waiting" | "indexing" | "ready" | "failed"; reason?: string; chars: number; can_change?: boolean; folder?: string | null; path?: string | null };
export type Provider = { name: string; format: string; model: string; window: number; compact_at: number; base_url: string; set_window: number | null; set_compact_at: number | null };

export async function call<T = unknown>(method: string, path: string, body?: unknown): Promise<T> {
  const response = await fetch(path, {
    method, headers: body ? { "Content-Type": "application/json" } : {}, body: body ? JSON.stringify(body) : undefined,
  }).catch(() => { throw new Error("Cannot reach the Turing server. Check that it is running, then try again."); });
  const data = await response.json();
  if (response.status === 401 && data.sign_in) { location.href = data.sign_in; throw new Error("Sign in to continue."); }
  if (!response.ok) throw new Error(data.error || String(response.status));
  return data as T;
}

export const title = (t: Task) => t.request.trim().split("\n")[0].slice(0, 90);
export const numberOf = (url?: string | null) => url?.match(/\/pull\/(\d+)/)?.[1];
export const prNumber = (t: Task) => numberOf(t.pull_request);
export const shortName = (repo: string) => repo.split("/").pop() ?? repo;

export const compact = (n: number) => new Intl.NumberFormat("en", { notation: "compact", maximumFractionDigits: 1 }).format(n);

export function ago(seconds: number) {
  if (!seconds) return "";
  const s = Math.max(0, Date.now() / 1000 - seconds);
  const [n, unit] = s < 60 ? [0, ""] : s < 3600 ? [s / 60, "m"] : s < 86400 ? [s / 3600, "h"] : [s / 86400, "d"];
  return unit ? `${Math.floor(n)}${unit} ago` : "just now";
}

export type Tone = "live" | "warn" | "ok" | "bad" | "dim";
// The one line a Task shows under its title in the sidebar.
export function line(t: Task): { text: string; tone: Tone } {
  const many = t.pull_requests?.length > 1;
  const pr = many ? ` · ${t.pull_requests.length} PRs` : prNumber(t) ? ` · PR ${prNumber(t)}` : "";
  if (t.dropped) return { text: "Dropped", tone: "dim" };
  if (t.waiting && LIVE.includes(t.status)) return { text: "Waiting for its Track", tone: "dim" };
  if (t.pending_approval) return { text: "Waiting for approval", tone: "warn" };
  switch (t.status) {
    case "queued": return { text: "Queued", tone: "dim" };
    case "running": return { text: t.kind === "ask" ? "Looking" : "Working", tone: "live" };
    case "paused": return { text: "Paused", tone: "warn" };
    case "unfinished": return { text: "Unfinished", tone: "warn" };
    case "pull_request_opened": return { text: t.direct ? `Committed to ${t.branch}${pr}` : t.track && !t.ready?.length ? `PR is open${pr}` : `PR is ready${pr}`, tone: "ok" };
    case "draft_opened": return { text: `Draft PR${pr}`, tone: "ok" };
    case "answered": return { text: "Answered", tone: "ok" };
    case "failed": return { text: "Failed", tone: "bad" };
    default: return { text: label(t.status), tone: "dim" };
  }
}

export const LIVE = ["queued", "running"];
export const label = (s: string) => ({ pull_request_opened: "Pull request opened", queued: "Queued", running: "Running",
  paused: "Paused", stopped: "Stopped", failed: "Failed" } as Record<string, string>)[s] ?? s.replace(/_/g, " ");

export type Insights = {
  tokens: { input: number; output: number; cached: number; compactions: number }; cache_hit: number | null; steps: number; seconds: number | null;
  tool_calls: number; tool_errors: number; approvals: { asked: number; rejected: number };
  outcome: "merged_clean" | "merged_edited" | "closed" | "open" | "failed" | "no_changes" | null;
  model: string | null; cost: { usd: number; estimated: boolean; price_date: number; source: "list" | "yours" } | null; failures: Failure[] };
export type Failure = { integration: string; operation: string; kind: string; message: string; state: "checked" | "kind_only" | "pending"; count: number; first: number; last: number; task_id?: string };

export type HostInsights = {
  days: number; generated: number;
  teammates: { total: number; active: number; list: { login: string; tasks: number; merged: number; active_hours: number }[];
    sessions: { started: number; ended: number; expired: number }; failures: Record<string, number> };
  tasks: { finished: Record<string, number>; pull_requests: Record<string, number> };
  cost: { usd: number | null; estimated: boolean; per_merged_pr: number | null; merged: number; unpriced: string[];
    models: { model: string; input: number; output: number; cached: number; usd: number | null }[] };
  integrations: { name: string; status: "ok" | "degraded" | "down" | "idle"; calls: number; errors: number; success_rate: number | null;
    p95_seconds: number | null; failures: Record<string, number> }[];
};

export type ContextUse = { parts: { key: string; label: string; tokens: number }[]; context: number; window: number; compact_at: number; compactions: number };

export type Finding = { id: number; repo: string; claim: string; checked: boolean; state: "offered" | "approved" | "rejected" | "replaced"; task_id: string;
  offered_by?: string | null; can_decide: boolean; can_delete?: boolean; replaces?: number | null; evidence: { type: string; path?: string; quote?: string; command?: string; expected?: string; reference?: string } };

// A chosen file as it is sent: text as text, and a PDF or DOCX as base64 (the Host reads its text when indexing).
export async function readFile(f: File): Promise<{ name: string; text?: string; data?: string }> {
  if (!/\.(pdf|docx)$/i.test(f.name)) return { name: f.name, text: await f.text() };
  const url = await new Promise<string>((ok, no) => { const r = new FileReader(); r.onload = () => ok(r.result as string); r.onerror = () => no(r.error); r.readAsDataURL(f); });
  return { name: f.name, data: url.slice(url.indexOf(",") + 1) };
}

export type AlertRule = { id: string; label: string; kind: "level" | "event"; comparison?: "lt" | "gt"; level: number | null; window: number | null; unit?: string; enabled: boolean };
export type AlertSettings = { rules: AlertRule[]; hook: boolean; host: { rules: AlertRule[]; hook: boolean } | null };
