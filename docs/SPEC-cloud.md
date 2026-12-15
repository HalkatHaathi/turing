# Spec: cloud deployment, GitHub sign-in and invites

Status: ready-for-agent. Builds on [SPEC.md](SPEC.md) (version 1) and replaces its Tailscale identity (stories 2, 3) and GitHub App (story 7). Tickets: `.scratch/cloud-agent/issues/18` to `21`. Decisions: ADR 0014 (each person's GitHub login), ADR 0015 (invites).

## Problem Statement

The service runs on one person's computer and recognises people by their Tailscale login. The team wants it on a cloud server anyone they invite can reach from a browser, where each person connects their own GitHub account, sees their own repositories and starts Tasks, and can try it on a laptop first.

## Solution

The **Host** is a single cloud server. A person opens its address, signs in with GitHub and lands in the web app. Their GitHub token (kept encrypted on the Host) clones, pushes and opens pull requests, so the pull requests are theirs. A **Teammate** can **Invite** others by email so they can watch their **Tasks**. The same code runs on a laptop (`localhost`, with a made-up-people dev login) and on the cloud (HTTPS in front, settings from the environment).

## User Stories

### Sign-in
51. As a person, I want to sign in with my GitHub account, so that I never make another password.
52. As a person, I want to stay signed in for 30 days and be able to sign out, so that I am not asked constantly but can leave a shared computer.
53. As a person who was not invited, I want to be told to ask a teammate for an invite, so that I know why I cannot enter.
54. As a person running this on my laptop, I want to sign in as made-up people (alice, jim), so that I can try invites with no GitHub account.

### Invites and watching
55. As a Teammate, I want to invite someone by email, so that they can watch my Tasks.
56. As a Teammate, I want an invite to a person who has not signed in yet to wait until they do, so that I can invite before they arrive.
57. As a Teammate, I want to remove an invite, so that the person stops seeing my Tasks.
58. As an invited person, I want to watch all of the inviter's Tasks, so that I know what they are doing.
59. As a Teammate, I want an invite to give no control, so that nobody else can spend my Provider key or touch my Sandbox.
60. As a Teammate, I want invites not to be passed on, so that Alice cannot show Jim my Tasks.
61. As a Teammate, I want to see who I have invited and who has invited me, so that I know who sees what.

### GitHub access
62. As a Teammate, I want to pick from my own repositories (owned, collaborator, organisation) with a search box, so that I need not type `owner/name`.
63. As a Teammate, I want to be refused a repository my GitHub login cannot reach, so that I cannot use someone else's access.
64. As a Teammate, I want my Task to pause with "reconnect GitHub" if GitHub revokes my token, so that nothing fails silently.
65. As a Teammate, I want my token kept encrypted and out of every Sandbox, so that repository code cannot take it.

### Running it
66. As the person deploying, I want every address, secret and first-user email read from the environment, so that the same code runs locally and in the cloud.
67. As the person deploying, I want only HTTPS reachable from outside and the app listening on this machine only, so that nobody bypasses sign-in.
68. As the person deploying, I want the Sandboxes' firewall to block the server's own public address, so that untrusted code cannot reach the Host through it.
69. As the person deploying, I want the database, keys and repository copies on one volume I can snapshot, so that replacing the server loses nothing.

## Implementation Decisions

- **Sign-in is in the app.** `/auth/login` sends the person to GitHub's OAuth page with a random `state`; `/auth/callback` checks `state`, swaps the code for a token, reads the GitHub login and the verified emails, and sets a signed session cookie. The cookie is HttpOnly, SameSite=Lax, 30 days, and `Secure` when the public address is https. The `Tailscale-User-Login` header is no longer read.
- A person is identified by their **GitHub login** (it replaces the Tailscale login everywhere a Task's creator is stored).
- OAuth App scopes: `repo` and `user:email`. Only *verified* emails count. The token is stored encrypted with the master key (as Provider keys are), in its own file beside the database, and is never listed, logged or given to a Sandbox.
- **Entry rule:** a first sign-in succeeds only if a verified email of the person matches a pending Invite or is in `BOOTSTRAP_EMAILS`. After that the person is a Teammate permanently, whatever happens to invites.
- **Invite:** inviter, invited email (lower-cased), created time. It is active for the person whose verified email matches. Removing it ends only that sharing.
- **Visibility:** a Task is visible to its Owner and to every person with an active Invite from the Owner. The Task list, a single Task, its event stream and its Changes are all filtered the same way; controls (stop, message, approve, panes, push, Start Sandbox, editor, terminal, browser) stay Owner-only as today.
- **Repository access:** `repo_ok` becomes "this person's token can read it", asked of GitHub at submit. Listing uses the person's own repositories. The GitHub App code (installations, JWT, installation tokens) is deleted.
- Clone, push and pull requests still happen on the Host, now with the Task Owner's token. A token GitHub refuses pauses the Task as "reconnect GitHub", using the existing pause path; signing in again restores it.
- Scheduled Automations run with their creator's stored token and pause the same way.
- **Dev login** (`--dev-login`): a page to sign in as made-up people with made-up verified emails. It refuses to start unless the server is bound to `127.0.0.1`, and replaces `--dev-user`.
- **Configuration** (environment or `.env`): `GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET`, `PUBLIC_URL` (the address people use, e.g. `http://localhost:8080`), `BOOTSTRAP_EMAILS` (comma separated). The session-signing key is generated into a file beside the database.
- **Cloud shape:** one EC2 instance; Caddy (HTTPS, automatic certificate) in front; the app on `127.0.0.1:8080`; Docker and Qdrant on the same machine; database, keys and repository copies under one data directory on a separate EBS volume with daily snapshots. The Sandbox firewall's blocked list gains the instance's own public IPv4 address. No ALB, no RDS, no multiple instances.
- State-changing requests keep today's same-origin check; the WebSocket and editor/browser pass-throughs use the new session instead of the header.

## Assumptions to confirm (not yet decided)

- **Connectors, Findings and Context items** belong to a repository (ADR 0011, 0012). We assume they stay per repository and are available to any Teammate whose own token can read that repository, rather than being visible only to the person who made them.
- A person's existing Providers, risky-command list and Automations move to the new identity by being created fresh; there is no migration from a Tailscale-era database.

## Testing Decisions

- Through the Task service seam and the web server, with GitHub faked at its HTTP edge (OAuth code swap, `/user`, `/user/emails`, `/user/repos`, repository reads): a stranger is refused, an invited email is let in, a pending Invite activates on sign-in, watching works and controlling does not, removing an Invite hides the Tasks, a revoked token pauses the Task, and the session cookie cannot be forged or replayed after sign-out.
- Dev login refuses a non-loopback bind.
- Real GitHub, Caddy and the EC2 steps are covered by a manual checklist in the deploy ticket.

## Out of Scope

An administrator role, sending invitation emails, organisation or team-wide invites, invites that grant control, several instances or a shared database, billing, signing in with anything but GitHub, and per-Task (rather than all-Task) invites.

## Build order

1. Sign-in and sessions (18).
2. Invites and visibility (19) and personal GitHub token (20), which can be done in either order after 18.
3. Cloud deployment (21).
