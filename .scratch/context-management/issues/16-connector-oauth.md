# 16: OAuth and reconnecting

**What to build:** A person connects a server that requires OAuth, and is asked to reconnect when authorization expires.

**Blocked by:** 14

**Status:** done except the real-server check

**Spec:** `../spec.md`, stories 34, 39, 40

- [x] OAuth 2.1 with PKCE, discovery, dynamic client registration, and a manual client ID fallback
- [x] The callback is on the Host's Tailscale address and tied to the person who started it
- [x] Tokens are refreshed automatically; a refused refresh or 401 shows "Needs reconnecting" beside the Connector
- [x] Only the person who connected can reconnect; others see who needs to
- [x] The address guard also covers discovery, authorization and token URLs
- [ ] Tried against a real OAuth MCP server the team uses (not done: only the fake OAuth MCP server in `tests/fake_mcp.py` was used)

Notes:
- Sign-in uses the SDK's `OAuthClientProvider` (discovery, dynamic client registration, PKCE S256, refresh). `Registry.begin_oauth` runs it in a thread that waits up to five minutes for the person's browser to return; `finish_oauth` hands the code over. A manual client ID (and optional secret) is used instead of registration when given.
- The callback is `GET /oauth/callback` on the address given with the new `--public-url` (the Host's Tailscale address); without it a sign-in is refused. It needs the Tailscale identity and only the person who started the sign-in is accepted (403 for anyone else, even with the right code and state). A denied or abandoned sign-in leaves nothing behind.
- Client registration and tokens are stored encrypted (table `oauth`), never listed. The token's expiry is saved too, so the Host refreshes in time without asking anyone (the SDK does not do this by itself after a restart, so the Host calls its private `_initialize` and sets the expiry: a shortcut to revisit when the SDK changes).
- A refused refresh, or a 401 that the saved sign-in cannot answer, makes the Connector "needs reconnecting" with the name of the person who connected it; the Host never opens a sign-in by itself. Only that person can reconnect (OAuth: `POST /api/connectors/<id>/reconnect` returns the sign-in address; token Connectors: the same route with a new token). Allowed tools and history are kept across a reconnection.
- Address guard: every request the sign-in makes goes through the same guard as other Connector calls (discovery, registration, token), and redirects are not followed. Tested only with the guard open (the fake server is on this computer), so the refusal of a private discovery address is not tested separately. The authorization address itself is opened by the person's browser, not the Host, and only http(s) is accepted.
- UI: "Sign in with OAuth" in the add form (client ID and secret optional), and Reconnect beside a Connector that needs it, for the person who connected it. Not checked in a browser.
