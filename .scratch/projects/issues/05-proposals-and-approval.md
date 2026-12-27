# 05: The Coordinator proposes, the Owner approves

**What to build:** The Coordinator proposes Tasks with briefs, repositories, Tracks and dependencies; approved ones become planned Tasks. Stories 75-77.

**Blocked by:** 03, 04

**Status:** done

**Spec:** `../../../docs/SPEC-projects.md`

- [x] Nothing starts before approval
- [x] The Owner can approve all or some, edit a brief and move a Task to another Track
- [x] Work that must stay in step is proposed as one Task
- [x] A follow-up is proposed and waits for approval too

Notes:
- No store: a proposal is a `proposal` event in the conversation's log and the Owner's answer a `decided` event. `POST /api/projects/<id>/decide`.
- The `propose_tasks` tool takes a whole plan or none of it, and says what is wrong. Declining a proposal declines what needs it.
- "One Task for work that must stay in step" is an instruction to the model, not something the Host can check.
- Approved Tasks run in Auto mode (no Review mode choice). A Task that cannot start stays proposed, with the reason shown.
