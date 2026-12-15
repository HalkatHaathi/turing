# 18: GitHub sign-in, sessions and dev login

**What to build:** A person signs in with GitHub (or, on a laptop, as a made-up person) and the app knows who they are from a signed cookie instead of the Tailscale header.

**Blocked by:** 09

**Status:** done (real GitHub not tried: needs your OAuth App; `BOOTSTRAP_EMAILS` is read in ticket 19, where it is first used)

- [x] `/auth/login`, `/auth/callback` (checks `state`), `/auth/logout`; scopes `repo` and `user:email`; only verified emails are kept
- [x] Session cookie: signed with a key in a file beside the database (mode 600), HttpOnly, SameSite=Lax, 30 days, `Secure` when `PUBLIC_URL` is https; a tampered, expired or signed-out cookie is refused
- [x] The person is their GitHub login everywhere a creator was stored; `Tailscale-User-Login` is no longer read (also removed from the pass-through's skipped headers)
- [x] Config from environment or `.env`: `GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET`, `PUBLIC_URL`, `BOOTSTRAP_EMAILS`; missing OAuth settings give a clear start-up message, not a half-working app
- [x] `--dev-login` replaces `--dev-user`: a page offering made-up people with made-up verified emails; refuses to start unless bound to `127.0.0.1`
- [x] Web: a sign-in page, the person's name and Sign out in the shell, and a "ask a teammate for an invite" page for refused people (entry rule itself is ticket 19; until then everyone who signs in is let in)
- [x] The terminal, editor and browser pass-throughs and the WebSocket use the session
- [x] Tests with GitHub faked at its HTTP edge: login round trip, wrong `state`, forged and expired cookies, sign-out, dev login refused on a non-loopback bind
- [x] README: Run and Web app sections describe local sign-in (registering the OAuth App with callback `http://localhost:8080/auth/callback`) and dev login
