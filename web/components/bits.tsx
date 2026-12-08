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
  <button {...rest} className={`inline-flex h-9 items-center gap-2 rounded-lg px-3.5 text-sm font-medium disabled:opacity-40 ${
    primary ? "bg-accent text-side hover:brightness-110" : "bg-raised text-ink hover:bg-line"} ${className}`} />
);

export const field = "w-full rounded-lg bg-surface px-3.5 py-2.5 text-ink placeholder:text-faint outline-none ring-1 ring-line focus:ring-dim";

export const Problem = ({ text }: { text: string }) => text ? <p role="alert" className="text-sm text-bad">{text}</p> : null;

const toneClass = { live: "bg-ok", warn: "bg-warn", ok: "bg-ok", bad: "bg-bad", dim: "bg-faint" };
export const toneText = { live: "text-ok", warn: "text-warn", ok: "text-dim", bad: "text-bad", dim: "text-faint" };
export const ToneDot = ({ tone }: { tone: keyof typeof toneClass }) =>
  <span aria-hidden className={`inline-block size-1.5 shrink-0 rounded-full ${toneClass[tone]} ${tone === "live" ? "animate-pulse" : ""}`} />;

export const Page = ({ title, children, wide }: { title: string; children: React.ReactNode; wide?: boolean }) => (
  <div className="h-full overflow-y-auto">
    <div className={`mx-auto px-5 py-10 md:px-10 ${wide ? "max-w-5xl" : "max-w-3xl"}`}>
      <h1 className="mb-8 text-xl font-semibold">{title}</h1>
      {children}
    </div>
  </div>
);

export const Chip = ({ children }: { children: React.ReactNode }) =>
  <span className="inline-flex h-8 items-center gap-1.5 rounded-md bg-raised px-3 text-[13px] text-dim">{children}</span>;
