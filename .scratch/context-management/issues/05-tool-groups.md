# 05: Tools loaded on demand

**What to build:** The agent starts with core tools and loads a group, starting with the browser, when it needs it.

**Blocked by:** None (can start immediately)

**Status:** done

**Spec:** `../spec.md`, stories 47

- [x] Browser tools are not listed until `load_tools` adds them; the instructions name the group in one line
- [x] A loaded group stays for the rest of the Task, including after resume and compaction
- [x] Question-only Tasks keep their read-only limits
- [x] A call to a tool that is not loaded tells the agent how to load it

Notes: the only group so far is `browser`; others join by adding a line to `GROUPS` in `loop.py`. Which groups are loaded is read from the `load_tools` calls in the Event log, so it holds across resume and compaction. Loading changes the tool list once, which costs the Provider's prompt cache once per group. A call to a tool that is not loaded is answered with the error and never reaches the browser. Question-only Tasks are offered `load_tools` and the browser tools, both read-only.
