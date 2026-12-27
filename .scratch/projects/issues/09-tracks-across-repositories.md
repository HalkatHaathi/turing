# 09: Tracks over several repositories

**What to build:** Commit-to-a-branch accepts Attached repositories: each gets the Track's branch and draft pull request when first changed.

**Blocked by:** 02

**Status:** done

**Spec:** `../../../docs/SPEC-projects.md`

- [x] `direct` accepts `attach`
- [x] A repository the Track has not touched yet gets a new draft pull request
- [x] Marking ready covers every pull request of the Track, if 08 is in
- [x] A push that fails in one repository is reported without losing the others

Notes:
- A Project Task with attached repositories now joins a Track like any other. Each repository follows its own branch: the Track's open pull request there, or else this Task's new one, opened as a draft. So the branch names can differ between repositories.
- A Track is still picked by the primary repository.
- `direct` with `attach` needs the named branch in every repository, and never creates it.
- The Coordinator cannot propose attached repositories.
