# 01: Task runs end to end with fakes

**What to build:** A person submits a Task from the command line; the Agent loop works in a local temporary Sandbox, logs every event and records a pull request. Provider and GitHub are faked.

**Blocked by:** None (can start immediately)

**Status:** ready-for-agent

- [ ] A Task submitted with a repository and request produces a recorded pull request containing the agent's changes
- [ ] The agent can read files, write files and run commands
- [ ] Every step is in the append-only Event log and survives a restart of the service
- [ ] A Provider failure or a run with no changes opens no pull request and says why
- [ ] Tests drive the Task service interface only
