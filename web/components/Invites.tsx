"use client";
import { useEffect, useState } from "react";
import { Trash2 } from "lucide-react";
import { call } from "@/lib/api";
import { Button, Problem, field } from "./bits";

type Invites = { invited: { email: string; signed_in: boolean }[]; invited_me: string[] };

export default function InvitesPage() {
  const [data, setData] = useState<Invites | null>(null), [email, setEmail] = useState(""), [error, setError] = useState("");
  useEffect(() => { call<Invites>("GET", "/api/invites").then(setData).catch((e) => setError(e.message)); }, []);
  const send = async (path: string, address: string) => {
    setError("");
    try { setData(await call<Invites>("POST", path, { email: address })); return true; } catch (x) { setError((x as Error).message); return false; }
  };
  return (
    <div className="mx-auto h-full max-w-2xl overflow-y-auto px-5 py-10">
      <h1 className="mb-8 text-xl font-semibold">Invites</h1>
      <section className="mb-12" aria-labelledby="invited">
        <h2 id="invited" className="mb-1 text-base font-semibold">People who can watch your Tasks</h2>
        <p className="mb-4 text-dim">Use the email on their GitHub account. They can watch all your Tasks, but not steer them or open their Sandboxes, and they cannot pass this on. Invites work one way: they need to invite you back to let you watch theirs. Send them this page&apos;s address yourself; no email is sent.</p>
        <ul className="mb-5 divide-y divide-line rounded-xl bg-surface">
          {data === null ? <li className="px-4 py-3 text-faint">Loading…</li> : data.invited.length === 0
            ? <li className="px-4 py-3 text-faint">Nobody yet.</li>
            : data.invited.map((i) => (
              <li key={i.email} className="flex items-center justify-between gap-3 px-4 py-3">
                <span className="min-w-0 flex-1 truncate">{i.email} <span className="text-dim">{i.signed_in ? "· signed in" : "· not signed in yet"}</span></span>
                <button aria-label={`Remove ${i.email}`} onClick={() => send("/api/invites/remove", i.email)} className="rounded-lg p-2 text-dim hover:text-bad"><Trash2 size={16} /></button>
              </li>))}
        </ul>
        <form onSubmit={async (e) => { e.preventDefault(); if (await send("/api/invites", email)) setEmail(""); }} className="flex gap-3">
          <input className={field} type="email" required placeholder="teammate@example.com" aria-label="Email to invite" value={email} onChange={(e) => setEmail(e.target.value)} />
          <Button primary type="submit">Invite</Button>
        </form>
        <Problem text={error} />
      </section>
      <section aria-labelledby="mine">
        <h2 id="mine" className="mb-1 text-base font-semibold">People whose Tasks you can watch</h2>
        <ul className="divide-y divide-line rounded-xl bg-surface">
          {data === null ? <li className="px-4 py-3 text-faint">Loading…</li> : data.invited_me.length === 0
            ? <li className="px-4 py-3 text-faint">Nobody has invited you yet.</li>
            : data.invited_me.map((n) => <li key={n} className="px-4 py-3">{n}</li>)}
        </ul>
      </section>
    </div>
  );
}
