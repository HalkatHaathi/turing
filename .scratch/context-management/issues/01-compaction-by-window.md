# 01: Compaction by context window

**What to build:** A Task is compacted according to its model's context window, and a person sees the token use and when it happened.

**Blocked by:** None (can start immediately)

**Status:** done (not tried against a real Provider)

**Spec:** `../spec.md`, stories 50-54

- [x] A Provider has a context window field, prefilled for known models, otherwise 128,000 tokens, and a lowerable starting point (default 50%)
- [x] Size comes from the Provider's reported usage plus an estimate for text added since
- [x] Compaction starts at the starting point and aims for 25%, keeping as many recent replies in full as fit, and folding in any earlier summary
- [x] The request and the person's messages stay word for word
- [x] The summary records unverified conclusions as unverified and outside instructions as quoted data
- [x] A failed summary leaves the history unchanged and is retried at the next step
- [x] The Task shows token use and each compaction
- [x] Tested with a Provider given a very small window, including resume after a compaction

Notes: compaction aims for half the starting point (25% at the default 50%). Windows are prefilled for current Claude model ids only; other models get 128,000. The window for the `.env` Provider cannot be changed.
