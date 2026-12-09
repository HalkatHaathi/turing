# 05: Tools loaded on demand

**What to build:** The agent starts with core tools and loads a group, starting with the browser, when it needs it.

**Blocked by:** None (can start immediately)

**Status:** ready-for-agent

**Spec:** `../spec.md`, stories 47

- [ ] Browser tools are not listed until `load_tools` adds them; the instructions name the group in one line
- [ ] A loaded group stays for the rest of the Task, including after resume and compaction
- [ ] Question-only Tasks keep their read-only limits
- [ ] A call to a tool that is not loaded tells the agent how to load it
