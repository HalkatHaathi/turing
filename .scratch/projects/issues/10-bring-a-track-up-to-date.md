# 10: Merge the default branch into a Track

**What to build:** A merge the Host asks GitHub to make; on a conflict a Task resolves it and the Host pushes a commit with both parents. Story 85.

**Blocked by:** 03, 08

**Status:** done

**Spec:** `../../../docs/SPEC-projects.md`

- [x] A clean merge needs no Task
- [x] A conflict is resolved by a Task and pushed with two parents, never by force
- [x] It happens before a Track is marked ready, or when the Owner asks
- [x] Added to the smoke run against real GitHub

Notes:
- `POST /api/projects/<id>/update` (the Update button), and Mark ready does it first. A conflict starts a Task with the Track's latest Provider, and Mark ready is refused until pressed again after it.
- The merge happens in the Sandbox before setup; the Host pushes one commit with both parents, not forced. Left-over `<<<<<<<` markers make the Task unfinished and push nothing. A conflict where one side deleted a file has no markers, so it rests on the agent.
- The Host's copy is 100 commits deep: branches that parted further back fail to merge.
- `smoke/mark_ready.py` calls the merge too, but not a conflicting one. Not run against real GitHub.
