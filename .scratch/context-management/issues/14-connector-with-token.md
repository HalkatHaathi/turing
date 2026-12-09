# 14: Connector with a token

**What to build:** A person connects an MCP server to a repository, and any Teammate's Task there can use its tools with approval.

**Blocked by:** 05, 08

**Status:** done

**Spec:** `../spec.md`, stories 23, 33, 35-38, 41, 43, 46

- [x] Add by HTTPS address (streamable HTTP, official MCP SDK) with a bearer token, after a warning that the team acts with this login
- [x] The token is encrypted and never listed, logged, sent to a model or put in a Sandbox
- [x] A Connector list like Claude Code's shows name, status (including unreachable), who connected and tools
- [x] Each Connector is a tool group; its tool names carry the Connector's name; results are quoted data
- [x] Every call waits for the Task creator's approval in both modes; an interrupted call is not blindly repeated
- [x] The person who connected or the Host owner removes it; it leaves the list and running Tasks cannot call it again
- [x] Private and Tailscale addresses are refused unless the Host owner allows them; names are resolved first; redirects are not followed with credentials
- [x] Tested against a fake MCP server

Notes:
- `cloud_agent/connectors.py`: `Registry` (SQLite `<db>.connectors`, token encrypted with the same master key as Provider keys), `judge` (address guard), `ConnectorView` (one Task's Connectors). Official `mcp` SDK 1.30.0 (pinned), streamable HTTP, a short-lived session per list or call; the Host never runs server code.
- Address guard: HTTPS only, except an allowed private address; no user name or password in the address; the name is resolved first and any private, loopback, link-local or Tailscale answer refuses it unless the Host owner switched on "allow private" (`POST /api/connectors/private`). The guard also runs on every outgoing request, and redirects are not followed (a redirect shows as unreachable), so the token never goes to another address.
- The token is never listed (the list shows the address without its query), never logged (httpx, httpcore and mcp loggers are at WARNING; error text is scrubbed of the token), never in an event or a model request, and never reaches a Sandbox.
- The agent is told once which Connectors exist (event `connectors`) and loads one with `load_tools` using its name; its tools are recorded in the log (`connector_tools`) so a resumed Task offers the same tools, named `<connector>__<tool>`, described as "an outside service". Results are wrapped as quoted data. Ask-only Tasks cannot load Connectors.
- Every Connector call goes through the approval gate in both modes (`approval_requested` names the Connector, the tool, the arguments and whose login). A call that was started when the Host stopped is reported as interrupted, never repeated.
- Removal by the person who connected it or the Host owner; a removed Connector is gone from the list and any call to it returns "was removed". Status: connected, "needs reconnecting" (the server answered 401/403) or unreachable, with the reason.
- UI: Connectors section on the Context page (list, Check, Remove, Add with the warning checkbox, the Host owner's private-address switch). Not checked in a browser.
- Not built here: "allow without asking" marks and per-call records (ticket 15), OAuth (ticket 16). A server that changes its tools between loading and calling is not detected (ticket 15's changed-tool rule). Tool list is read at load time; a Task keeps the one it loaded.
