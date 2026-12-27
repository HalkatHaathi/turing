# 02: Tracks: one branch, one pull request (one repository)

**What to build:** A Task in a Project joins a Track the person picks or starts a new one. The first opens a draft pull request; later ones commit to its branch. ADR 0018. Stories 79, 81, 83.

**Blocked by:** 01

**Status:** done

**Spec:** `../../../docs/SPEC-projects.md`

- [x] Two Tasks in a Track leave one draft pull request with both commits
- [x] At most one Task or follow-up is active in a Track; the next waits
- [x] Unrelated Tracks run together, within the existing limit of 3
- [x] After the pull request is merged or closed, the next Task starts a new branch
- [x] A waiting Task takes no queue slot and survives a restart

Notes:
- A Track has no table: it is the Tasks whose `submitted` event holds its id. A waiting Task is not queued; `TaskService._advance` queues the oldest one when the Track is free (after a finish, a trash, and at start-up).
- A later Task logs `joined` with the Track's open branch and uses the commit-to-a-branch path. Its own pull request outcome is not polled; the first Task's is.
- A paused Task keeps the Track until continued, stopped or trashed.
- A Task with attached repositories has no Track (ticket 09).
