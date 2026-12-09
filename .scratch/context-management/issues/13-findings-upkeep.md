# 13: Stale and managed Findings

**What to build:** Old Findings stop being repeated and people can clean them up.

**Blocked by:** 12

**Status:** done

**Spec:** `../spec.md`, stories 31, 32

- [x] A file-backed Finding is hidden while the file differs from when it was checked
- [x] People can list a repository's Findings with their state and delete approved ones (Task creator or Host owner rule applies)

Notes:
- The first box was built with ticket 12: a file-backed Finding keeps the file's hash and is left out (and counted in `findings_hidden`) at Task start while the file differs or is gone. It shows again if the file goes back to what it was.
- The list (`GET /api/findings?repo=`) shows every Finding with its state for everyone; `can_decide` (offered) and `can_delete` (approved) say whether the asker is the offering Task's creator or the Host owner. `POST /api/findings/<id>/delete` removes an approved Finding for good (403 for others, 400 for one that is not approved). A rejected or replaced Finding stays listed as a record; it cannot be deleted.
- Shortcut: the list does not say which Findings are currently hidden because their file changed, since the web server has no Sandbox to read the file in.
