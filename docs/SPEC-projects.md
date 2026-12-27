# Spec: Projects

Status: draft, for review. Builds on [SPEC.md](SPEC.md) and [SPEC-cloud.md](SPEC-cloud.md). Terms: **Project**, **Coordinator**, **Track** in the [glossary](../GLOSSARY.md). Decisions: ADR 0018 (related Tasks share one branch).

## Problem Statement

A **Task** is one request. A larger goal takes many of them, and today a person has to split it up, remember which depends on which, start each at the right moment and keep the results together themselves.

## Solution

A **Project** is a goal with one ongoing conversation with a **Coordinator**. The Coordinator plans the goal as Tasks grouped into **Tracks**, starts them once the person approves, and reports back. Related Tasks share a branch and a pull request; unrelated Tracks run side by side. It all keeps going with the person's browser closed.

## User Stories

### Projects
70. As a Teammate, I want to create a Project with a goal and a list of repositories, so that the work has one home.
71. As an Owner, I want to edit the goal and repositories, so that the Project can follow the work.
72. As an Owner, I want the Project to stay open until I archive it, so that it can take on new goals.
73. As an invited person, I want to watch an inviter's Projects without controlling them, so that I know what is planned and what is running.

### Coordinator
74. As an Owner, I want to talk to the Coordinator and have it read the Project's repositories, so that its plan fits the code.
75. As an Owner, I want it to propose Tasks, each with a brief, repositories and Track, and start none until I approve, so that a misread goal costs me nothing.
76. As an Owner, I want to approve all or some of a proposal at once, edit a brief and move a Task to another Track, so that the plan is mine.
77. As an Owner, I want work that must stay in step planned as one Task, so that two agents never guess at each other's changes.
78. As an Owner, I want to be told when a Task finishes, fails or gets stuck, and what it suggests next, so that I need not poll.
79. As an Owner, I want to start a Task in a Project myself, in a Track I pick or a new one, so that I am not limited to the Coordinator's plan.
80. As an Owner, I want the Coordinator to see my Tasks as it sees its own, so that its plan accounts for them.

### Tracks
81. As an Owner, I want related and dependent Tasks to share one branch and pull request, so that they are reviewed together.
82. As an Owner, I want a dependent Task to start as soon as the one it needs has committed, so that nothing waits for a merge.
83. As an Owner, I want unrelated Tracks to run side by side and the rest to queue, so that work is parallel without overloading the Host.
84. As an Owner, I want each Track's pull request to stay a draft until I say it is done, so that nobody merges half of it.
85. As an Owner, I want a Track brought up to date with the default branch before it is marked ready, or when I ask, so that it can be merged.

### Failure
86. As an Owner, I want to be asked before a failed Task is retried, so that retries do not spend my key unseen.
87. As an Owner, I want its dependent Tasks held until I answer, so that being away loses nothing.
88. As an Owner, I want declining the retry to drop that Task and everything depending on it, so that nothing is built on work that does not exist.

## Implementation Decisions

- **A Track Task is an ordinary Task.** Same Sandbox, Owner, Provider choice, Live view and Event log, plus the Project and Track it belongs to. Its first event records both.
- **Projects store.** A new SQLite file beside the database, like Automations: Projects, and the Coordinator's proposals until approved. An approved Task is an ordinary Task at once, naming its Track and what it needs; a held one is simply not queued yet, so it takes no queue slot.
- **One writer per Track.** At most one Task or follow-up is active in a Track. The next starts when it ends.
- **Running limit.** No new limit: Project Tasks use the existing `tasks` queue (3 at once for the whole Host).
- **Ready to start:** every Task it depends on ended with `pull_request_opened` or `no_changes`. Any other ending is a failure, including `stopped` and `unfinished`. A `paused` Task is not ended: it is reported and its dependents stay held.
- **Track branch.** The first Task of a Track works as today and opens the pull request, as a draft. Later ones use the existing commit-to-a-branch path (`from_branch`, `direct`) on that branch. After the pull request is merged or closed, the next Task starts a new branch (ADR 0007). Marking a draft ready is a new GitHub call.
- **Extension needed: several repositories.** `direct` refuses `attach` today. It must accept it, committing to the Track's branch in each repository the Task changes, and opening a draft pull request in a repository the Track has not touched yet.
- **Extension needed: merge commits.** A Task's work reaches GitHub as a patch in a single-parent commit, which cannot express a merge. Bringing in the default branch or another Track is a merge the Host asks GitHub to make. On a conflict, a Task resolves it and the Host pushes a commit with both parents.
- **Across Tracks.** A Task that needs work from two Tracks joins one and first has the other's branch merged into it. Its pull request says which pull request to merge first.
- **Coordinator.** The Agent loop with a reader over the repository copies, as a Question uses (ADR 0013): no Sandbox. It runs on the `questions` queue with the Owner's Provider. Its conversation is the Project's own event log. Its only actions are: read the Project's Tasks and their results, propose Tasks, propose a follow-up or retry, propose marking a Track ready. Every proposal waits for the Owner.
- **Waking.** When a Task in the Project ends or pauses, one event is added to the Project and the Coordinator takes a turn. Events that arrive during a turn are handled together in the next one.
- **Memory.** Nothing new passes between Tasks: a Task gets its brief, approved Findings (ADR 0012) and Context items. The brief is shown before approval. Task output the Coordinator reads is data, not instructions, and it can only propose.
- **Approvals.** Risky commands and Review mode are unchanged and answered only by the Owner.
- **Web.** A Projects section in the sidebar; a Project page with the conversation, proposals, and Tasks grouped by Track with their pull requests and the Project's total cost. Visibility and Owner-only control follow ADR 0015.

## Assumptions to confirm (not yet decided)

- Prompts appear in the app only, with no Slack message.
- Scheduled Automations stay outside Projects.
- A Task that changed nothing counts as a result, so its dependents start.
- An existing Task cannot be moved into a Project.
- A dropped Task stays listed, and can be proposed again.

## Testing Decisions

- Through the Task service seam with the scripted Provider, local Sandbox and recording GitHub, as in SPEC.md: nothing starts before approval; a dependent stays held until its need ends well; one writer per Track; unrelated Tracks run together; a failure prompts, and declining drops the whole chain; two Tasks in a Track leave one pull request with both commits; a held Task survives a restart of the service.
- Through the web server: a watcher sees a Project and cannot approve, message or edit it.
- Real GitHub drafts and merges are covered by the smoke run.

## Out of Scope

Shared control of a Project, live messaging between running Tasks, the Coordinator starting or retrying anything by itself, per-Project spending limits, automatic memory, Slack prompts, merging pull requests from the app.

## Build order

1. Projects, and person-started Tasks in them.
2. Tracks on one repository: shared branch, one writer, held Tasks, draft pull request.
3. Coordinator: conversation, proposals, approval, waking.
4. Failure prompts and dropping.
5. Tracks across several repositories.
6. Merging the default branch and other Tracks.
