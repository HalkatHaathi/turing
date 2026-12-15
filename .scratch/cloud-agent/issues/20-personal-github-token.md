# 20: Each person's GitHub token replaces the GitHub App

**What to build:** Clone, push and pull requests use the Task Owner's own GitHub token; the repository picker lists their repositories; the GitHub App code goes.

**Blocked by:** 18

**Status:** done, except two parts noted below

- [x] Token from sign-in kept encrypted (master key, own file beside the database), never listed, logged or given to a Sandbox; replaced on each sign-in
- [x] `repo_ok` asks GitHub whether this person's token can read the repository; the same check for every Attached repository; failure lists the repositories refused
- [ ] Repository picker: the list is the person's own (owned, collaborator, organisation; first 1,000) and `/api/repos?q=` searches it, but the composer's dropdown has no search box or paging yet
- [x] Host clones, pushes and opens pull requests with the Owner's token; pull requests are authored by them; the Repository copy is still shared but fetched with the right person's token and only readable by Tasks whose Owner can reach that repository
- [ ] A token GitHub refuses pauses the Task as "reconnect GitHub"; signing in again lets it continue (done). An Automation whose person has no working token is skipped quietly at its time instead of pausing (not done)
- [x] Remove the GitHub App path: installations, JWT, installation tokens, `GITHUB_APP_*` settings, `github-app.pem` handling; README, SPEC story 7 and the glossary no longer mention it
- [x] Decide and note: Connectors, Findings and Context items stay per repository and are usable by anyone whose own token can read that repository (SPEC-cloud assumption)
- [x] Tests with GitHub faked: submit refused for an unreachable repository, token never appears in events or a Sandbox, revoked token pauses and resumes
