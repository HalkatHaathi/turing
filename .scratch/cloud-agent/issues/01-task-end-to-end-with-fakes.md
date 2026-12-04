# 01: Task runs end to end with fakes

**What to build:** A person submits a Task from the command line; the Agent loop works in a local temporary Sandbox, logs every event and records a pull request. Provider and GitHub are faked.

**Blocked by:** None (can start immediately)

**Status:** done

- [x] A Task submitted with a repository and request produces a recorded pull request containing the agent's changes
- [x] The agent can read files, write files and run commands
- [x] Every step is in the append-only Event log and survives a restart of the service
- [x] A Provider failure or a run with no changes opens no pull request and says why
- [x] Tests drive the Task service interface only
