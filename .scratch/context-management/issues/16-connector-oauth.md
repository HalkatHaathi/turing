# 16: OAuth and reconnecting

**What to build:** A person connects a server that requires OAuth, and is asked to reconnect when authorization expires.

**Blocked by:** 14

**Status:** ready-for-agent

**Spec:** `../spec.md`, stories 34, 39, 40

- [ ] OAuth 2.1 with PKCE, discovery, dynamic client registration, and a manual client ID fallback
- [ ] The callback is on the Host's Tailscale address and tied to the person who started it
- [ ] Tokens are refreshed automatically; a refused refresh or 401 shows "Needs reconnecting" beside the Connector
- [ ] Only the person who connected can reconnect; others see who needs to
- [ ] The address guard also covers discovery, authorization and token URLs
- [ ] Tried against a real OAuth MCP server the team uses
