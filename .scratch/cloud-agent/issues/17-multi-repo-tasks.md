# 17: Tasks across several repositories

**What to build:** A Task has a primary repository and up to four attached ones (same owner, all writable). The agent changes any of them and a pull request opens in each repository it changed.

**Blocked by:** 16

**Status:** in progress (core done; latest-code rule, version check, comments still open)

- [x] Submit takes `repo` plus `attach` (names; one owner; no duplicates; at most 5 in all); the web composer attaches repositories as chips. Refused up front, listing every repository the App is not installed on
- [x] Sandbox: one folder per repository under the working root, named after the repository; a one-repository Task keeps the repository at the root
- [x] Per repository: setup, test command, baseline, and the test report; only changed repositories are re-tested
- [x] Each pull request opens as soon as its repository is ready; a failure the agent can fix (rejected push, patch no longer applies, file too large) goes back to it, up to 5 rounds per repository, then `unfinished`; failures no code change fixes (auth, no installation, network, GitHub down) retry and then pause for a person
- [x] With two or more pull requests open, each gets a "Related pull requests" list, added at the end
- [ ] Always the latest code: open pull request → tip of its `agent/<task>` branch; merged → latest default branch and a new branch `agent/<task>-2` and pull request; closed unmerged → comments if any are read and addressed, otherwise the saved patch is re-applied on the latest default branch; never pushed → saved patch re-applied
- [ ] Version check before every push: the remote head is compared with the recorded base; moved and applies cleanly → tests re-run on the new base; conflict → the agent is told and redoes it (counts as a round)
- [ ] Comments (conversation, review, commit) on closed and open pull requests are read; private repository: every human; public: owner, members and collaborators only; given to the agent as quoted data, never instructions
- [ ] The agent is briefed once per attempt: repositories and folders, each starting point, comments, the rule to finish with a pull request in every repository it changes
- [x] Event log: per-repository events carry `repo` (none means primary, so old logs read as before); the API keeps `pull_request` and adds `pull_requests`; `added`/`removed` are totals
- [x] Web: one pull request chip per repository, Changes grouped by repository, one Review row per pull request, "PR is ready · 2 PRs", attached repositories on Automations
