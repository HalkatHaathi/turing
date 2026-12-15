# 04: Sign-in sessions and auth failures

**What to build:** Count Sign-in sessions, their length, active Teammates and sign-in failures by kind.

**Blocked by:** 01

**Status:** done

**Spec:** `../spec.md`

- [x] Active Teammates per day and week
- [x] Failures stored by kind, never by email or login

Notes:
- Counted under `signin`: `session` (started, ended and expired, with its length in seconds; an expired one is counted when the next session clears it, so its length is the full 30 days), `active` (once an hour per Teammate, on a signed-in request; distinct Teammates per day or week come from these rows' hashed `who`), and `failure` by kind: bad_state, code_refused, bad_login, unreachable, github_error, not_invited, unknown_person. Failures carry no Teammate.
- `SignInError` gained a `kind`. Sessions saved before this have no start time, so only their start is missing: nothing is counted for them at the end.
- Not counted: requests with no or a bad cookie (a page asking to sign in is normal), and GitHub token problems after sign-in, which show as errors of the `github` integration.
