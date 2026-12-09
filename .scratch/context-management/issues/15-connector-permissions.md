# 15: Allow without asking, and call history

**What to build:** The person who connected controls which tools run unasked and sees what was done in their name.

**Blocked by:** 14

**Status:** ready-for-agent

**Spec:** `../spec.md`, stories 42, 44, 45

- [ ] Only that person can mark a tool, and only marked tools skip approval
- [ ] A change to a tool's name, description or input schema removes the mark
- [ ] Each call is listed with its Task and the Teammate who created it
