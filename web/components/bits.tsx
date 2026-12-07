import { label } from "@/lib/api";

const tone = (s: string) => s === "paused" || s === "queued" ? "bg-warn" : s === "failed" ? "bg-bad"
  : s === "stopped" ? "bg-faint" : "bg-ok";

export function Dot({ status }: { status: string }) {
  const live = status === "running";
  return <span aria-hidden className={`inline-block size-2 rounded-full ${tone(status)} ${live ? "animate-pulse" : ""}`} />;
}

export function Status({ status }: { status: string }) {
  return <span className="inline-flex items-center gap-2 text-dim"><Dot status={status} />{label(status)}</span>;
}

export const Button = ({ primary, className = "", ...rest }: React.ButtonHTMLAttributes<HTMLButtonElement> & { primary?: boolean }) => (
  <button {...rest} className={`inline-flex h-9 items-center gap-2 rounded-full px-4 text-sm font-medium disabled:opacity-40 ${
    primary ? "bg-ink text-ground hover:bg-white" : "bg-raised text-ink hover:bg-line"} ${className}`} />
);

export const field = "w-full rounded-xl bg-surface px-3.5 py-2.5 text-ink placeholder:text-faint outline-none ring-1 ring-line focus:ring-dim";

export const Problem = ({ text }: { text: string }) => text ? <p role="alert" className="text-sm text-bad">{text}</p> : null;
