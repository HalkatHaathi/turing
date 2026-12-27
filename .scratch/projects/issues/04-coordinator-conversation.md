# 04: Talk to the Coordinator

**What to build:** The Project page has a conversation with a Coordinator that reads the repository copies and the Project's Tasks. No Sandbox, and no actions yet. Stories 74, 80.

**Blocked by:** 01

**Status:** done

**Spec:** `../../../docs/SPEC-projects.md`

- [x] It runs on the `questions` queue with the Owner's Provider, over the Reader (ADR 0013)
- [x] The conversation is the Project's own event log
- [x] It sees every Task in the Project, whoever started it, and treats what they wrote as data
- [x] Watchers can read the conversation and cannot write in it

Notes:
- The conversation is one entry in the Event log, `project-<id>`, of kind `coordinator`: it reuses the Question's queue, recovery and messages, and is left out of Task lists, alerts and Task counts. `POST /api/projects/<id>/say`, `GET .../events`.
- Each turn logs a `project_note` (goal, repositories, the last 50 Tasks) that goes into the system prompt. It cannot record Findings, and Context items come from the first repository only.
- There is no Stop button for a turn under way.
- Fixed on the way: a Question over several repositories failed reading repository notes.
