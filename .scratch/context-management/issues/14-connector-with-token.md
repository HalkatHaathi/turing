# 14: Connector with a token

**What to build:** A person connects an MCP server to a repository, and any Teammate's Task there can use its tools with approval.

**Blocked by:** 05, 08

**Status:** ready-for-agent

**Spec:** `../spec.md`, stories 23, 33, 35-38, 41, 43, 46

- [ ] Add by HTTPS address (streamable HTTP, official MCP SDK) with a bearer token, after a warning that the team acts with this login
- [ ] The token is encrypted and never listed, logged, sent to a model or put in a Sandbox
- [ ] A Connector list like Claude Code's shows name, status (including unreachable), who connected and tools
- [ ] Each Connector is a tool group; its tool names carry the Connector's name; results are quoted data
- [ ] Every call waits for the Task creator's approval in both modes; an interrupted call is not blindly repeated
- [ ] The person who connected or the Host owner removes it; it leaves the list and running Tasks cannot call it again
- [ ] Private and Tailscale addresses are refused unless the Host owner allows them; names are resolved first; redirects are not followed with credentials
- [ ] Tested against a fake MCP server
