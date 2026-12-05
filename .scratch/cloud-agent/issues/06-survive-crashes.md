# 06: Survive crashes

**What to build:** DBOS resumes interrupted Tasks from Checkpoints.

**Blocked by:** 01

**Status:** done

- [x] A killed Task resumes with its code changes, at most twice, then pauses with the reason
- [x] An interrupted command is checked, not blindly rerun
- [x] A bad key or empty balance pauses at once

Checked against a real Docker run killed midway. DBOS restarts an interrupted Task; how often it may be resumed is counted in the Event log, so that Host, Sandbox and Provider faults share one limit.
