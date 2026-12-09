# 08: File items, replace and delete

**What to build:** A person uploads text, Markdown and code files, sees the repository's items, and replaces or deletes them.

**Blocked by:** 07

**Status:** ready-for-agent

**Spec:** `../spec.md`, stories 2, 6, 13, 14, 15, 24

- [ ] Items list shows who added each one
- [ ] Only the uploader or the Host owner (a new Host setting) can replace or delete
- [ ] Replacement is all or nothing; searches see only current versions; old files and vectors are removed
- [ ] Unchanged content is not embedded again
- [ ] A running Task is told that passages from a replaced or deleted item are outdated
- [ ] `.env` and key files are refused; the screen warns that secrets inside ordinary files are not detected
- [ ] 10 MB per file; uploaded names are never used as Host paths
- [ ] The index can be rebuilt from the files on the Host
- [ ] Web routes check identity
