# 09: Items for one Task, and several repositories

**What to build:** A person adds items to one Task, when submitting or while it runs, and multi-repository Tasks see all their repositories' items.

**Blocked by:** 08

**Status:** done

**Spec:** `../spec.md`, stories 8-10, 23

- [x] Items can be added in the composer and to a running Task by its creator
- [x] A Task's items are invisible to other Tasks and removed when the Task is deleted
- [x] A Task across several repositories searches the items of all of them

Notes:
- Items of a Task are filed under the scope `task:<id>`; a Task searches and reads its repositories' scopes plus its own through a `TaskView`, so another Task, and the repository list, never see them. The repository routes refuse names starting `task:`.
- Added in the composer ("Add files", read in the browser, sent as text with the request: all are checked before the Task exists, and one refused file stops the Task from starting) or by the creator to a working Task (`POST /api/tasks/<id>/context`, "Add a file for this Task"). The first search waits up to 60 s for items given with the request; items added later are found by the agent's own `search_context`.
- Several repositories: the search already used every repository of the Task; now tested.
- Deleting a Task: the product has no Task deletion yet, so `TaskService.delete_task` (creator only, not while working) was added with no screen or route; it removes events, saved outputs, and the Task's items, files and vectors. A route and button are left for when Tasks can be deleted.
- Changing a Task's own item tells only that Task.
- Not tried in a browser: the two new file pickers.
