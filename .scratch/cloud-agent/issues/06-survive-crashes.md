# 06: Survive crashes

**What to build:** DBOS resumes interrupted Tasks from Checkpoints.

**Blocked by:** 01

**Status:** ready-for-agent

- [ ] A killed Task resumes with its code changes, at most twice, then pauses with the reason
- [ ] An interrupted command is checked, not blindly rerun
- [ ] A bad key or empty balance pauses at once
