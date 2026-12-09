# 07: The agent searches and reads Context items

**What to build:** The agent finds what the starting passages missed, by meaning or by exact name.

**Blocked by:** 06

**Status:** ready-for-agent

**Spec:** `../spec.md`, stories 20-22

- [ ] `search_context` combines meaning and keyword matches by rank
- [ ] `read_context` returns an item or part of it, within the Task's scope only
- [ ] Both are available to question-only Tasks
- [ ] The instructions state the order of trust between messages, code, Findings, Context items and Connector results
- [ ] The stream shows what was read
- [ ] Retrieval quality is tried on real team documents with the real model
