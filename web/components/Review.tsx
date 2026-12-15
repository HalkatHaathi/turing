"use client";
import { useState } from "react";
import { ExternalLink, GitPullRequest } from "lucide-react";
import { ago, numberOf, shortName, title, Task } from "@/lib/api";
import { Button, field, Page, Problem } from "./bits";

export default function Review({ tasks }: { tasks: Task[] }) {
  const [repo, setRepo] = useState(""), [url, setUrl] = useState(""), [error, setError] = useState("");
  const all = tasks.flatMap((t) => t.pull_requests.map((p) => ({ t, p }))).sort((a, b) => b.t.updated - a.t.updated);
  const prs = all.filter(({ p }) => !repo || p.repo === repo);
  const repos = [...new Set(all.map(({ p }) => p.repo))];
  const groups = [
    { name: "Waiting for review", rows: prs.filter(({ t }) => t.status !== "draft_opened") },
    { name: "Drafts", rows: prs.filter(({ t }) => t.status === "draft_opened") },
  ];
  const go = (e: React.FormEvent) => {
    e.preventDefault();
    if (!/^https:\/\/github\.com\/[^/\s]+\/[^/\s]+\/pull\/\d+/.test(url.trim())) return setError("Paste a link to a GitHub pull request.");
    setError(""); window.open(url.trim(), "_blank", "noopener");
  };
  return (
    <Page title="Review" wide>
      <div className="mb-8 flex flex-wrap items-start gap-3">
        <select aria-label="Repository" value={repo} onChange={(e) => setRepo(e.target.value)} className="h-10 rounded-full bg-raised px-4 text-dim">
          <option value="">All repositories</option>{repos.map((r) => <option key={r}>{r}</option>)}
        </select>
        <form onSubmit={go} className="ml-auto flex flex-wrap items-center gap-2">
          <input aria-label="Pull request URL" className={`${field} !w-72`} value={url} onChange={(e) => setUrl(e.target.value)} placeholder="Paste pull request URL" />
          <Button primary>Go to pull request</Button>
        </form>
      </div>
      <Problem text={error} />
      {prs.length === 0 ? <p className="rounded-2xl bg-surface p-8 text-center text-dim">No pull requests yet. A Task that finishes its work opens one, and it shows up here.</p>
        : groups.filter((g) => g.rows.length).map((g) => (
          <section key={g.name} className="mb-8" aria-label={g.name}>
            <h2 className="mb-2 text-xs text-faint">{g.name} <span className="tabular-nums">{g.rows.length}</span></h2>
            <ul className="divide-y divide-line rounded-2xl bg-surface">{g.rows.map(({ t, p }) => (
              <li key={p.url} className="flex items-center gap-4 px-4 py-3">
                <GitPullRequest size={16} className="shrink-0 text-ok" aria-hidden />
                <a href={`#/tasks/${t.id}`} className="min-w-0 flex-1 hover:underline">
                  <span className="block truncate">{title(t)} <span className="text-faint">{t.pull_requests.length > 1 ? `${shortName(p.repo)} ` : ""}{numberOf(p.url) ? `#${numberOf(p.url)}` : `committed to ${t.branch}`}</span></span>
                  <span className="block truncate text-xs text-faint">{ago(t.updated)} · {t.creator ?? "agent"} · {p.repo}</span></a>
                <span className="text-xs tabular-nums"><span className="text-ok">+{p.added}</span> <span className="text-bad">−{p.removed}</span></span>
                <a href={p.url} target="_blank" rel="noreferrer" aria-label="Open on GitHub" className="rounded-lg p-2 text-dim hover:text-ink"><ExternalLink size={15} /></a>
              </li>))}</ul>
          </section>))}
    </Page>
  );
}
