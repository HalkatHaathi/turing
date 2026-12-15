import { Failure } from "@/lib/api";

const when = (t: number) => new Date(t * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
const name = (s: string) => s.replace(/_/g, " ");

// Why things failed: the message was cleaned of personal data before it was kept; where that could not be done only the kind shows
export default function FailureList({ failures, empty }: { failures: Failure[]; empty: string }) {
  if (failures.length === 0) return <p className="text-faint">{empty}</p>;
  return (
    <ul className="divide-y divide-line/60 text-[13px]">
      {failures.map((f, i) => (
        <li key={i} className="py-2.5">
          <div className="flex flex-wrap items-baseline justify-between gap-x-3">
            <span><span className="font-medium">{name(f.integration)}</span> <span className="text-dim">{name(f.operation)} · {name(f.kind)}</span></span>
            <span className="tabular-nums text-faint">{f.count > 1 ? `${f.count}× · ` : ""}last {when(f.last)}</span>
          </div>
          <p className={`mt-0.5 break-words ${f.message ? "text-dim" : "text-faint"}`}>{f.message || (f.state === "pending" ? "Checking the message…" : "Only the kind is kept: the message could not be checked for personal data.")}</p>
        </li>))}
    </ul>
  );
}
