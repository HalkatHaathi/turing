# 06: The Coordinator reports on its own

**What to build:** When a Task in the Project ends or pauses, the Coordinator takes a turn: what happened and what it suggests next. Story 78.

**Blocked by:** 05

**Status:** done

**Spec:** `../../../docs/SPEC-projects.md`

- [x] One event per Task ending or pausing; events during a turn are handled together in the next
- [x] It only proposes; it never starts, approves a Risky command or approves an edit

Notes:
- The Host logs a `news` event in the conversation for each Task that ends or pauses, then gives the Coordinator one turn for all it has not heard of. A turn that is running or paused is followed by another.
- It wakes only once the Owner has talked to it, since each turn spends their key, and not in an archived Project. After a restart the Host picks up news not yet heard.
- It can only read and propose, so it can start and approve nothing.
