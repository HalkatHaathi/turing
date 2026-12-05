# 07: Time limits, Continue and follow-ups

**What to build:** Sandbox lifetime rules and follow-up work.

**Blocked by:** 06

**Status:** done

- [x] 30 idle minutes and 90 minutes maximum are enforced
- [x] At 80 minutes a handoff note and Checkpoint are saved and the Task pauses
- [x] Continue starts a fresh Sandbox; follow-ups add commits to the same pull request

The idle limit is met by removing a Sandbox as soon as its Task stops working. Keeping one warm for 30 idle minutes moves to ticket 14, where a person can use it.
