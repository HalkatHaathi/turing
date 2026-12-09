# 06: A typed Context item reaches the agent

**What to build:** A person types a Context item for a repository, and the next Task on it starts with the matching passages.

**Blocked by:** None (can start immediately)

**Status:** ready-for-agent

**Spec:** `../spec.md`, stories 1, 7, 11, 19, 22, 25

- [ ] Add text for a repository in the web app; its state shows waiting, indexing, ready or failed with a reason
- [ ] Qdrant runs in Docker on the Host's loopback with a key; a test shows a Sandbox cannot reach it
- [ ] A local Embedder indexes passages in the background; a deterministic fake is used in tests
- [ ] At Task start and on follow-up, matching passages with their sources take at most 5% of the window and 8,000 tokens
- [ ] The passages are recorded in the Event log, shown in the stream, and not searched again on resume
- [ ] Items of another repository never appear
- [ ] If search is unavailable the Task runs and says why
- [ ] Memory and indexing speed beside three Sandboxes are measured and noted in this ticket
