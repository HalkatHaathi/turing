# 02: Real model through the OpenAI-compatible format

**What to build:** A real model drives the Agent loop. The OpenAI-compatible format comes first because the first Provider is OpenRouter; the Anthropic format is ticket 11.

**Blocked by:** 01, 03 (a real model must not run commands on the Host)

**Status:** done (run on 2026-12-04 with recursive/flint-v1.1:free on a throwaway repository)

- [x] A Task runs with a real model and a person's key and optional base URL
- [x] The key never enters the Sandbox or the Event log
