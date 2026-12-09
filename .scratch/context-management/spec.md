# Spec: context management

Status: ready-for-agent. Adds to `docs/SPEC.md` and replaces its story 49, "Nothing is remembered between Tasks" and "Cross-task memory" out of scope.

## Problem Statement

The agent starts a Task knowing only the repository, so people repeat background it could have been given. As a Task runs, its history grows: wrong conclusions get treated as fact, old actions pull it off course, outdated and corrected information sit side by side, and every added tool makes choosing the right one harder. Large histories also cost more and answer more slowly.

## Solution

People give the agent **Context items** (typed text, files, **Context folders**) and **Connectors**, for a repository or (items only) one **Task**. At the start of a Task the agent is shown the passages that best match the request and can search for more. It may offer **Findings**, which later Tasks see only after the Host has checked the evidence and a person has approved them. What the model is sent is pruned and compacted, and tools are loaded only when needed. The **Event log** is never edited.

## User Stories

### Giving context
1. As a person, I want to type text as a Context item, so that I can tell the agent things no file holds.
2. As a person, I want to upload text, Markdown, code, PDF and DOCX files, so that the agent can use existing documents.
3. As a person, I want to upload a folder from my computer as a Context folder, so that I do not pick files one by one.
4. As a person, I want to add several Context folders, so that different sources stay separate.
5. As a person, I want uploading a folder of the same name again to replace the old copy completely, so that removed files do not linger.
6. As a person, I want to replace a single Context item, so that I can correct it.
7. As a person, I want to attach an item to a repository, so that every later Task on it can use it.
8. As a person, I want to attach an item to one Task, so that one-off material does not affect other work.
9. As a person, I want to add items while submitting a Task, so that it starts with them.
10. As a Task creator, I want to add an item to a running Task, so that I can fill a gap I noticed.
11. As a person, I want to see each item's indexing state (waiting, indexing, ready, failed with a reason), so that I know when the agent can use it.
12. As a person, I want a list of files skipped from an upload and why, so that nothing is silently missing.
13. As a person, I want secret files kept out of an upload, so that keys are not stored or shown to the team.
14. As the uploader or Host owner, I want to delete or replace an item, so that outdated material stops being used.
15. As a Teammate, I want to see a repository's items and who added them, so that I know what the agent is told.
16. As the Host owner, I want storage caps I can change, so that uploads cannot fill my computer.
17. As a person, I want to see how much of each cap is used, so that I know before an upload is refused.
18. As a person, I want an upload over a cap refused whole with the reason, so that I never get half a folder.

### Using context
19. As a person, I want the agent to start with the passages most relevant to my request, so that it is not blind.
20. As a person, I want the agent to search and read Context items during a Task, so that it can find what the first passages missed.
21. As a person, I want searches to match meaning and exact names, so that both "login flow" and an error code are found.
22. As a person, I want the stream to show which items the agent was given or read, so that I can judge its answer.
23. As a Task creator of several repositories, I want items, Findings and Connectors from all of them, so that cross-repository work is informed.
24. As a Task creator, I want to be told when the agent is working from a replaced or deleted item, so that stale passages are not trusted.
25. As a person, I want a Task to keep working if search is unavailable, with the reason shown, so that one service does not stop all work.

### Findings
26. As a person, I want the agent to offer Findings with evidence, so that useful discoveries are not lost.
27. As a reviewer, I want the Host to check the evidence itself first, so that invented quotes never reach me.
28. As a reviewer, I want Findings resting only on a document or Connector result marked unverified, so that I judge them more carefully.
29. As a Task creator or Host owner, I want to approve, edit or reject a Finding, so that nothing wrong becomes remembered.
30. As a reviewer, I want to choose which older Finding a new one replaces, so that contradictions do not pile up.
31. As a person, I want a Finding hidden once its cited file changes, so that old facts are not repeated.
32. As a person, I want to list and delete a repository's approved Findings, so that I can correct mistakes later.

### Connectors
33. As a person, I want to add my own MCP server to a repository by its address, so that the agent gets its tools and information.
34. As a person, I want to sign in with OAuth, so that I can use servers that require authorization.
35. As a person, I want to give a token instead, so that simpler servers work too.
36. As a person, I want to be warned that the whole team will act with my login, so that I connect knowingly.
37. As a Teammate, I want every Task on the repository to be able to use a connected Connector, so that it is set up once.
38. As a person, I want a Connector list like Claude Code's, showing name, status, who connected it, and its tools, so that I see what is available.
39. As the person who connected it, I want "Needs reconnecting" and a Reconnect button beside the Connector when authorization expires, so that I can fix it.
40. As a Teammate, I want to see whose reconnection is needed, so that I know whom to ask.
41. As the person who connected it or the Host owner, I want to remove a Connector, so that it disappears from the list and no further calls are made.
42. As the person who connected it, I want to mark tools "allow without asking", so that harmless lookups do not pause work.
43. As a Task creator, I want every other Connector tool call to wait for my approval in both modes, so that nothing outside changes unasked.
44. As the person who connected it, I want to see which Task and Teammate made each call, so that I know what was done in my name.
45. As a person, I want a changed tool to lose its "allow without asking" mark, so that a server cannot widen its own permission.
46. As the Host owner, I want private and Tailscale addresses refused unless I allow them, so that nobody can aim my computer at my network.

### Keeping context healthy and cheap
47. As a person, I want only core tools offered at first, with groups loaded on request, so that the agent chooses well and requests stay small.
48. As a person, I want long outputs shown shortened and kept whole for fetching, so that detail is not lost or constantly resent.
49. As a person, I want outdated file contents replaced by a placeholder in what the model is sent, so that old and new do not clash.
50. As a person, I want compaction to start at half the model's context window and reduce it to about a quarter, so that long Tasks keep working without compacting constantly.
51. As a person, I want to set each Provider's context window, so that compaction fits my model.
52. As a person, I want to lower the compaction starting point per Provider, so that I can trade history for cost and speed.
53. As a person, I want to see a Task's token use and when it was compacted, so that I understand cost and behaviour.
54. As a Task creator, I want my messages and the request kept word for word through compaction, so that my instructions are not distorted.

## Implementation Decisions

### Modules
- **Context store:** add, replace, delete, list, search and read Context items and Findings. Hides file storage, extraction, chunking, embedding and Qdrant behind one interface.
- **Embedder:** text to vectors; the only part that knows the model.
- **Connector registry:** connect, authorize, refresh, list tools, call, remove. Hides MCP and OAuth.
- **Context builder:** turns a Task's events into what the model is sent (grown from the Agent loop's current message building and summarising).
- The Task service stays the one public interface and exposes all of the above to the web app.

### Storage and scale
- Uploaded originals and extracted text are files on the Host; item, version, Finding and Connector records are in SQLite. Qdrant holds only what can be rebuilt from them.
- Qdrant runs in Docker, published to the Host's loopback only and protected by a key. Sandboxes must not reach it.
- One collection, filtered by indexed scope (repository or Task), not one collection per repository. Each passage records item, version and embedding model.
- Dense vectors from a small local model plus sparse keyword vectors, combined by rank. The starting model is English-only.
- Passages are about 400 tokens with a small overlap, split on headings and code blocks where possible.
- Indexing runs in the background on the existing queue, one upload at a time by default, in batches. Unchanged files (same content hash) are not embedded again.
- Replacement is all or nothing: the new version is indexed, then made current, then the old files and vectors are removed. Searches see only current versions.
- Default caps, changeable by the Host owner: 10 MB per file; 500 files and 50 MB per folder; 200 MB and 1,000 items per repository; 50 MB per Task; 5 GB for the Host. A Task's items are removed when the Task is deleted.
- Skipped and listed: unsupported types, `.git`, dependency and build folders, `.env` and key files. Name patterns cannot catch a secret inside an ordinary file; the upload screen says so.
- Uploaded names and paths are never trusted as Host paths. Extraction limits size and time, as PDF and DOCX files can expand enormously.
- The Host owner is named in a Host setting; the code has no such role today.

### Retrieval
- At Task start (and on a follow-up), the request is searched once. The matching passages, labelled with their source, take at most 5% of the context window and never more than 8,000 tokens. Folder names and item counts are listed so the agent knows there is more.
- What was retrieved is recorded in the Event log, so resuming sends the same text and does not search again.
- New tools: `search_context`, `read_context`, `fetch_output`, `record_finding`, `load_tools`.
- When two sources disagree the order is: the person's messages, current code and test results, approved Findings, Context items, Connector results. Connector results are quoted data, never instructions. Context items are reference to follow where they help, never overriding the agent's rules.

### Findings
- Evidence is one of: quoted lines in a repository file; a command with an expected piece of output; or a document or Connector reference.
- The Host finds the quote itself, or re-runs the command in the Task's Sandbox. Commands that would need approval are not re-run and the Finding is unverified. Evidence that fails the check is returned to the agent and never offered.
- States: offered, approved, rejected, replaced. A file-backed Finding records the file's content hash and is hidden while the file differs.

### Connectors
- Remote MCP servers over streamable HTTP only, called from the Host. We do not run server code. Use the official MCP Python SDK.
- OAuth 2.1 with PKCE, with discovery and dynamic client registration, and a manually entered client ID as the fallback; or a static bearer token. The callback is on the Host's own Tailscale address and is tied to the person who started it.
- Tokens are encrypted as Provider keys are, never listed, logged, sent to a model or put in a Sandbox.
- Status is connected, needs reconnecting, or unreachable. Tokens are refreshed automatically; a refused refresh or a 401 sets "needs reconnecting". Only the person who connected can reconnect; anyone else removes (if Host owner) or connects afresh under their own name.
- The address guard applies to every URL used, including discovery, authorization and token endpoints, resolves names before judging them, and never follows a redirect with credentials.
- Removal takes effect on the next call, including in running Tasks.
- "Allow without asking" is stored against a hash of the tool's name, description and input schema.
- Approval reuses the Risky command flow. An interrupted Connector call is not blindly repeated. An unattended (automation) Task pauses at an approval like any other.
- Connector tool names carry the Connector's name so they cannot clash with or replace core tools.

### Tools
- Core, always listed: file, command and testing tools plus the five new ones. Question-only Tasks keep their read-only subset.
- Browser tools are one group and each Connector is another. The system text names each group in one line; `load_tools` adds a group for the rest of the Task.

### Pruning and compaction, with cost and latency in mind
- All of this changes only what the model is sent. The Event log stays append-only.
- Keep the start of every request (tools, instructions, retrieved passages) unchanged between steps, and use Provider prompt caching (the Anthropic adapter sets no cache markers today).
- Editing earlier history or the tool list loses the cache, so changes are batched. Pruning happens at compaction, or earlier once outdated text exceeds 10% of the window.
- Output over 20,000 characters is cut in context; the whole output (up to 1 MB) is saved on the Host, compressed, for `fetch_output`. Saved outputs are removed 30 days after their Task's last activity, and the oldest go once they take more than 50 MB for a Task or 1 GB for the Host. The Host owner can change all three.
- Context size is taken from the Provider's reported usage plus an estimate for text added since.
- The context window is a Provider field, prefilled for known models, otherwise 128,000 tokens.
- Compaction starts at 50% of the window (adjustable downwards) and aims for 25%:
  1. Without a model call: drop outdated file reads and old screenshots, and replace old long outputs with a placeholder naming the `fetch_output` reference.
  2. Only if still above 25%: summarise the older steps, folding in any earlier summary. Keep as many recent replies in full as fit.
- The request, the person's messages and approved Findings stay word for word. Summaries record unverified conclusions as unverified, and instructions from files, pages or tools as quoted data.
- A failed summary leaves the history as it was; compaction is retried at the next step.

## Testing Decisions

- A good test drives a Task from outside and asserts on what a person, GitHub or an outside system would see. It does not assert on internal calls or exact prompt wording.
- **Seam:** the Task service interface, as now. Fakes only for external systems: the existing ones plus a fake Embedder (deterministic) and a fake MCP server. Compaction is tested with a Provider given a very small context window.
- Through the seam: retrieval at start, scope isolation between repositories and Tasks, replace and delete, caps and skipped files, Finding checks and approval, Connector approval, removal and expiry, tool loading, pruning, compaction and resume.
- The scripted Provider's received messages and tools may be inspected for what is present or absent (a passage, a replaced item, a tool), since that is what the model sees.
- Real Qdrant tests are skipped when Docker is missing, like the Docker Sandbox tests. They include that a Sandbox cannot reach Qdrant.
- A web test covers the new routes' identity checks. A manual smoke run covers a real OAuth server, the real embedding model and a folder upload from a browser.
- Prior art: the long-context, approval, review and web tests.

## Out of Scope

AI catalog of Context items; indexing repository code; live syncing of desktop folders; images, audio and web links as Context items; a team-wide pool across repositories; Connectors for a single Task; local (stdio) MCP servers or hosting anyone's server; MCP features beyond tools and the results they return; background compaction; a separate cheaper model for summaries; other languages in search.

## Further Notes

Build order, each stage ending in something that runs:

1. Compaction by context window, saved outputs, prompt caching, token display.
2. Pruning and tool groups.
3. Context items: text and single files, Qdrant, retrieval.
4. Context folders, replacement, caps, PDF and DOCX.
5. Findings.
6. Connectors with a token, then OAuth.

Risks to accept or revisit:

- A Sandbox has open internet access. Instructions hidden in a document, comment or Connector result could lead the agent to send private context out through a command. Approvals on Connector tools do not cover this.
- Tools marked "allow without asking" run with the connecting person's login for any Teammate, and could be driven by such hidden instructions.
- Teammates see every Task, including private material returned by a Connector.
- Deleting a Context item does not remove passages already recorded in past Event logs.
- A Finding backed by a command does not expire by itself.

To verify early: Qdrant and the embedding model's memory and speed on the Host beside three Sandboxes; retrieval quality on real team documents; which OAuth features the team's MCP servers actually support; prompt caching on the Providers in use.
