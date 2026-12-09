# 02: Prompt caching

**What to build:** Repeated parts of a request are read from the Provider's cache, so long Tasks cost less and answer faster.

**Blocked by:** 01

**Status:** done

**Spec:** `../spec.md`, stories 53

- [x] The start of each request (tools, instructions, anything fixed at Task start) is identical between steps
- [x] The Anthropic format sets cache markers
- [x] Cached tokens are counted correctly in context size and shown with token use
- [x] Checked once against a real Provider; the saving is noted in this ticket

Check with: `.venv/bin/python -m smoke.prompt_cache anthropic.env` (two small real requests).

Notes: OpenAI-compatible servers get no marks; those that cache by themselves are counted. Dropping old screenshots still changes earlier history and loses the cache from there (ticket 04). The cache lasts 5 minutes, so a longer wait (an approval, a slow test run) pays full price once.

2026-12-08: the check was tried and stopped at the first request: 403, "The token is expired". Still not run.

2026-12-08, claude-sonnet-5-5 through the team gateway: request 1: 9546 tokens in, 0 from the cache; request 2: 9555 in, 9542 from the cache. At list prices that is about 95% less for the input of the second request.
