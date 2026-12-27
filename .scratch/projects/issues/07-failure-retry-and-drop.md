# 07: Ask before retrying, drop the chain if declined

**What to build:** A failed Task (including stopped and unfinished) prompts the Owner to retry or drop. Stories 86-88.

**Blocked by:** 03

**Status:** done

**Spec:** `../../../docs/SPEC-projects.md`

- [x] Dependents stay held until the Owner answers, however long
- [x] Retry runs the Task again; dependents start when it has a result
- [x] Declining drops the Task and everything that depends on it, directly or not
- [x] Dropped Tasks stay listed

Notes:
- Retry and Drop are on the Project page (`POST /api/tasks/<id>/retry` and `/drop`, Owner only). Retry is a follow-up on the same Task; a Task with a follow-up is no longer dropped.
- Any ending other than a pull request or no changes asks, a draft pull request opened by hand included.
- Dropping leaves dependents that already delivered as they are.
- The question is only on the Project page; there is no notification beyond the existing ones.
