# 03: Planned Tasks that wait for others

**What to build:** A planned Task (brief, repositories, Track, what it depends on) is stored as held and submitted only when everything it needs has a result. Story 82.

**Blocked by:** 02

**Status:** done

**Spec:** `../../../docs/SPEC-projects.md`

- [x] It starts once each need ends with `pull_request_opened` or `no_changes`, with no merge
- [x] Any other ending, or a paused need, leaves it held
- [x] Planned Tasks are shown on the Project page with what they wait for
- [x] A held Task survives a restart

Notes:
- No planned-Task store: a held Task is an ordinary Task with `needs` in its `submitted` event, not queued until `_advance` finds every need met. Ticket 05 stores only unapproved proposals.
- A need must be in the same Project, repository and Track (cross-repository: 09, across Tracks: 11).
- There is no separate "dropped" yet: stop the held Task (07 adds the prompt).
