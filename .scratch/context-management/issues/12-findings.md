# 12: Findings: offered, checked, approved, used

**What to build:** The agent offers a Finding, the Host checks it, a person approves it, and a later Task uses it.

**Blocked by:** 08

**Status:** ready-for-agent

**Spec:** `../spec.md`, stories 23, 26-30

- [ ] `record_finding` takes evidence: quoted file lines, a command with expected output, or a document or Connector reference
- [ ] The Host checks the quote or re-runs the command; failed evidence goes back to the agent and is never offered
- [ ] Commands needing approval are not re-run; those and document or Connector evidence are marked unverified
- [ ] The Task creator or Host owner approves, edits or rejects, and can name an older Finding it replaces
- [ ] Later Tasks on the repository (or any of a Task's repositories) can retrieve approved Findings only
- [ ] Approved Findings stay word for word through compaction
