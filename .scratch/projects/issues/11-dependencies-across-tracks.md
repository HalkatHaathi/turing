# 11: A Task that needs two Tracks

**What to build:** The Task joins one Track, and the other Track's branch is merged into it first.

**Blocked by:** 10

**Status:** done

**Spec:** `../../../docs/SPEC-projects.md`

- [x] It starts once the needs in both Tracks have results, with no merge to the default branch
- [x] The other branch is merged in before it starts, using 10
- [x] Its pull request says which pull request to merge first

Notes:
- The Task merges the other Track in its own Sandbox, with ticket 10's merge commit, so clean and conflicting merges take one path. The commit merged is chosen once, in an `across` event.
- If the other pull request was already merged, the default branch is brought in instead and nothing is listed under "Merge first".
- Two Tracks at most, one repository, and both needs in that repository.
- The Coordinator's proposals can ask for this; the form on the Project page cannot (one choice: a Track or a need).
- Not run against real GitHub.
