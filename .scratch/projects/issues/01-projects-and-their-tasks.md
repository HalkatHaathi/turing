# 01: Projects and the Tasks in them

**What to build:** A Teammate creates a Project (goal, list of repositories), sees it in the sidebar, and starts an ordinary Task in it from the Project page. Stories 70-73, 79.

**Blocked by:** none

**Status:** done

**Spec:** `../../../docs/SPEC-projects.md`

- [x] A Projects store beside the database; a Task's first event records its Project
- [x] The goal and repositories can be edited, and the Project archived
- [x] A Task in a Project picks its repositories from the Project's list
- [x] The Project page lists its Tasks, their pull requests and the total cost
- [x] An invited person can watch and cannot create, edit or start anything

Notes:
- `projects.py` keeps them in `<db>.projects`; a Task's `submitted` event holds `project`. The limits on a Project Task are checked in `TaskService.submit`.
- Total cost counts trashed Tasks too and says how many have no known price. Watchers are not sent it.
- A Question cannot be part of a Project. An archived Project can be restored.
