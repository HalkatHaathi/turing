# Cloud Coding Agent

A tool for a small team: hand it a repository and a task, watch it work, get a pull request.

## Language

**Task**:
A plain-text request against a **Primary repository** and any **Attached repositories**, whose intended outcome is a pull request in each repository it changes.
_Avoid_: Job, ticket, prompt

**Primary repository**:
The repository a **Task** is about: its title, follow-ups and status come from it.
_Avoid_: Main repo, root repo

**Attached repository**:
A further repository a person adds to a **Task**. The agent can read and change it like the **Primary repository**, and it gets its own pull request only if it changed.
_Avoid_: Extra repo, linked repo, dependency

**Base**:
The commit of a repository that a **Task**'s changes were made on. It is compared with the repository's current head before anything is pushed.
_Avoid_: Snapshot, version

**Agent loop**:
Our own cycle of model calls, tool use and context management that carries out a **Task**.
_Avoid_: Brain, engine

**Sandbox**:
The isolated environment on the **Host** in which a **Task**'s code is read, changed and run.
_Avoid_: VM, cloud, workspace

**Host**:
The team member's own computer that runs the service everyone connects to.
_Avoid_: Cloud layer, server

**Teammate**:
A person other than the **Host** owner who submits and watches **Tasks** on the **Host**.
_Avoid_: Customer, user account

**Live view**:
Where a person follows and steers a running **Task** and works in its **Sandbox**.
_Avoid_: IDE, dashboard

**Pane**:
One part of the **Live view** that a person can open, close and arrange: files, editor, terminal, browser or changes.
_Avoid_: Panel, window, tab

**Hand edit**:
A change a person makes to a **Task**'s code themselves, in its **Sandbox**.
_Avoid_: Manual change, user edit

**Check test**:
A temporary test the **Agent loop** writes to prove a **Task** is done, removed before the pull request.
_Avoid_: Custom test, scratch test

**Delivered test**:
A unit test that ships in the pull request, written only when the repository already has unit tests.
_Avoid_: PR test

**Pre-existing failure**:
A test that already failed before the **Agent loop** changed anything; it is listed in the pull request, not fixed.
_Avoid_: Broken baseline

**Event log**:
The append-only record of everything that happened in a **Task**.
_Avoid_: Session, history, transcript

**Checkpoint**:
The **Event log** plus the saved code changes from which a **Task** can resume in a new **Sandbox**.
_Avoid_: Backup, save point

**Review mode**:
The setting in which each of the agent's edits is shown with a **Change summary** for a person to approve or reject. Rejecting reverts the edit; an edit nobody reviews stays.

**Auto mode**:
The setting in which the agent edits without approval.
_Avoid_: Autonomous mode

**Risky command**:
A command that deletes something that existed before the **Task**, or destroys data. It needs a person's approval in both **Review mode** and **Auto mode**.
_Avoid_: Dangerous command

**Change summary**:
A plain account of what changed in a file and what the change does.
_Avoid_: Diff description

**Context item**:
A piece of reference material a person gives the agent (typed text or an uploaded file), belonging either to a repository or to one **Task**. It stays as uploaded until replaced.
_Avoid_: Attachment, document, memory

**Context folder**:
**Context items** uploaded together as a copy of a folder on a person's computer. Uploading it again replaces the whole copy.
_Avoid_: Synced folder, mount

**Finding**:
Something the agent learned, offered with its evidence. Later **Tasks** see it only after a person approves it.
_Avoid_: Memory, note, learning

**Connector**:
A repository's link to an outside MCP server, giving the agent further tools and information in that repository's **Tasks**. The whole team shares it until it is removed.
_Avoid_: Integration, plugin

**Provider**:
The model service a person chooses to power the **Agent loop**, with their API key and, if needed, its base URL.
_Avoid_: Model, vendor
