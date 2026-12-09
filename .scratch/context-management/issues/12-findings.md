# 12: Findings: offered, checked, approved, used

**What to build:** The agent offers a Finding, the Host checks it, a person approves it, and a later Task uses it.

**Blocked by:** 08

**Status:** done

**Spec:** `../spec.md`, stories 23, 26-30

- [x] `record_finding` takes evidence: quoted file lines, a command with expected output, or a document or Connector reference
- [x] The Host checks the quote or re-runs the command; failed evidence goes back to the agent and is never offered
- [x] Commands needing approval are not re-run; those and document or Connector evidence are marked unverified
- [x] The Task creator or Host owner approves, edits or rejects, and can name an older Finding it replaces
- [x] Later Tasks on the repository (or any of a Task's repositories) can retrieve approved Findings only
- [x] Approved Findings stay word for word through compaction

Notes:
- `record_finding(claim, evidence, path, quote, command, expected, reference, repo)`: evidence is `file` (path and a quote of at least 10 characters; whitespace is ignored when matching), `command` (command and at least 3 characters of expected output), `document` or `connector` (a reference). In a Task of several repositories a file path starts with the repository's folder; `repo` names which repository the other kinds are about (default: the primary). Question Tasks may offer Findings too.
- The Host reads the file or re-runs the command in the Task's Sandbox. A command that needs approval is never run for a check (no approval is asked) and the Finding is marked unverified; document and Connector evidence is unverified. Failed evidence comes back to the agent as an error and nothing is stored. File-backed Findings keep the path in the repository and the file's SHA-256.
- Storage: a `findings` table in the Context store's SQLite file; states offered, approved, rejected, replaced. Approving may edit the claim and name one older approved Finding of the same repository to replace.
- Who: the offering Task's creator or the Host owner (`/api/findings/<id>/approve|reject`, 403 otherwise). Listed on the Context page for everyone, with controls for those who may decide.
- Use: at the start of a Task and of a follow-up, approved Findings of the Task's repositories (up to about 8,000 characters, newest first) are recorded in the `context` event and put in the instructions word for word, marked checked or UNVERIFIED with their source; the instructions rank them above Context items. A Finding whose file hash differs now (or whose file is gone) is hidden and counted in `findings_hidden`. Because they live in the instructions, summaries and pruning never touch them.
- Shortcuts: no search of Findings (the newest fill the room; the rest are not shown); `search_context` still searches only Context items. Listing and deleting approved Findings later is ticket 13.
- Tests use a `RiskyList` for the commands that need approval, as the approval tests do: without one nothing counts as risky.
- Not tried in a browser (the Context page is out of the sidebar in the working tree, from someone else's uncommitted change); the page compiles. Not tried with a real model: whether it offers good Findings.
