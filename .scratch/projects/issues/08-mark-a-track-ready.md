# 08: Mark a Track's pull request ready

**What to build:** The Owner says a Track is done and its draft pull request is marked ready. Story 84.

**Blocked by:** 02

**Status:** done

**Spec:** `../../../docs/SPEC-projects.md`

- [x] Only the Owner can do it, and not while a Task in the Track is active
- [x] The Coordinator may propose it once 05 is in
- [x] Added to the smoke run against real GitHub

Notes:
- Mark ready on the Project page (`POST /api/projects/<id>/ready`), or approve the Coordinator's proposal (`propose_tasks` with `ready`). Refused while a Task in the Track is queued, working, held or paused.
- GitHub takes a draft out of draft only over GraphQL; where the plan has no drafts, the `[Draft]` title prefix is removed.
- There is no smoke run script for the whole app, so this adds `smoke/mark_ready.py`. It has not been run against real GitHub.
