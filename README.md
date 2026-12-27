# Turing: a cloud coding agent

Hand it a repository and a task, and get a pull request. Design: [docs/SPEC.md](docs/SPEC.md), terms: [GLOSSARY.md](GLOSSARY.md), decisions: [docs/adr/](docs/adr/), work: `.scratch/cloud-agent/issues/`.

## Documentation

The product is called **Turing**; in the code it is `cloud_agent`. Start with the [technical handbook](https://baranamoy13.atlassian.net/wiki/spaces/~712020719065c4904249ec8106c25135fad512/pages/622593) on Confluence (access to the Atlassian site is needed).

| Topic | Confluence pages |
|---|---|
| How it works | [Architecture](https://baranamoy13.atlassian.net/wiki/spaces/~712020719065c4904249ec8106c25135fad512/pages/589826), [life of a Task](https://baranamoy13.atlassian.net/wiki/spaces/~712020719065c4904249ec8106c25135fad512/pages/655361), [Agent loop](https://baranamoy13.atlassian.net/wiki/spaces/~712020719065c4904249ec8106c25135fad512/pages/557058), [Sandboxes and security](https://baranamoy13.atlassian.net/wiki/spaces/~712020719065c4904249ec8106c25135fad512/pages/655379), [storage and recovery](https://baranamoy13.atlassian.net/wiki/spaces/~712020719065c4904249ec8106c25135fad512/pages/688129) |
| Using and running it | [Running, configuring and deploying](https://baranamoy13.atlassian.net/wiki/spaces/~712020719065c4904249ec8106c25135fad512/pages/589845), [HTTP API](https://baranamoy13.atlassian.net/wiki/spaces/~712020719065c4904249ec8106c25135fad512/pages/655415), [tests and evals](https://baranamoy13.atlassian.net/wiki/spaces/~712020719065c4904249ec8106c25135fad512/pages/688147), [glossary, decisions and known gaps](https://baranamoy13.atlassian.net/wiki/spaces/~712020719065c4904249ec8106c25135fad512/pages/622611) |
| Screens | [All screens and routes](https://baranamoy13.atlassian.net/wiki/spaces/~712020719065c4904249ec8106c25135fad512/pages/655397): [sign-in](https://baranamoy13.atlassian.net/wiki/spaces/~712020719065c4904249ec8106c25135fad512/pages/557076), [Home](https://baranamoy13.atlassian.net/wiki/spaces/~712020719065c4904249ec8106c25135fad512/pages/720897), [Task](https://baranamoy13.atlassian.net/wiki/spaces/~712020719065c4904249ec8106c25135fad512/pages/655433), [Ask](https://baranamoy13.atlassian.net/wiki/spaces/~712020719065c4904249ec8106c25135fad512/pages/688165), [Review](https://baranamoy13.atlassian.net/wiki/spaces/~712020719065c4904249ec8106c25135fad512/pages/622629), [Automations](https://baranamoy13.atlassian.net/wiki/spaces/~712020719065c4904249ec8106c25135fad512/pages/557094), [Projects](https://baranamoy13.atlassian.net/wiki/spaces/~712020719065c4904249ec8106c25135fad512/pages/589863), [Memory and Findings](https://baranamoy13.atlassian.net/wiki/spaces/~712020719065c4904249ec8106c25135fad512/pages/688183), [Connectors](https://baranamoy13.atlassian.net/wiki/spaces/~712020719065c4904249ec8106c25135fad512/pages/655451), [Invites](https://baranamoy13.atlassian.net/wiki/spaces/~712020719065c4904249ec8106c25135fad512/pages/622647), [Settings](https://baranamoy13.atlassian.net/wiki/spaces/~712020719065c4904249ec8106c25135fad512/pages/655469), [Host insights](https://baranamoy13.atlassian.net/wiki/spaces/~712020719065c4904249ec8106c25135fad512/pages/622665) |

In the repository: [spec](docs/SPEC.md), [Projects spec](docs/SPEC-projects.md), [evals](docs/EVAL.md), [glossary](GLOSSARY.md), [decisions](docs/adr/), [deploy checklist](deploy/CHECKLIST.md), tickets in `.scratch/`.

## Status

Done: tickets 01 (core flow), 02 (real model, OpenAI-compatible), 03 (Docker Sandbox), 04 (real pull requests), 05 (testing rules), 06 (surviving crashes) and 07 (time limits and follow-ups) 08 (queue) 09 (web app: submit and watch) 10 (stop and messages) 11 (choose a provider) and 12 (risky command approval). Since then: Ask, Context and Findings, Connectors, observability (Insights, alerts, Failure log, OTLP), Projects with shared Tracks, and evals.

## Run

Needs Python 3.13, git, openssl and a running Docker (for example `colima start`). One Python package is needed: DBOS. The first run builds the Sandbox image, which downloads packages.

```bash
python3.13 -m venv .venv
```

```bash
.venv/bin/pip install -r requirements.txt
```

```bash
.venv/bin/python -m cloud_agent /path/to/a/git/repo "Say hello" --script smoke/docker-replies.json
```

With a real model instead of a script, copy `.env.example` to `.env`, add your key and model (any OpenAI-compatible server that supports tool calls), and leave out `--script`:

```bash
.venv/bin/python -m cloud_agent /path/to/a/git/repo "Fix the typo in the README"
```

## GitHub

Real pull requests are made with the token of the person who started the Task: signing in with GitHub (below) leaves it on the Host, encrypted with the master key beside the database (`<db>.tokens`), and each sign-in replaces it. It is never listed, logged or given to a Sandbox, and pull requests are authored by that person. A repository can be used only if that person's own token can read it, and the picker lists the repositories they own, collaborate on or reach through an organisation. If GitHub stops accepting a token, the Task pauses as "reconnect GitHub": sign in again, then continue it. Local directories (`python -m cloud_agent /path/to/repo "…"`) need no GitHub at all; a command-line Task on a GitHub repository has no signed-in person, so it cannot run.

The Host clones and pushes with a short-lived token limited to that one repository. Neither the token nor the key enters the Sandbox. If pushing or opening the pull request fails, the work is saved and can be opened as a draft. The agent pushes to its own `agent/<task>` branch and never merges. The App's write permission would allow more, so protect your default branch with a ruleset. GitHub Actions may run on a pushed branch, with the repository's secrets, before anyone has reviewed the code: check your workflows' triggers. Git LFS is not supported: a new file matching an LFS pattern is committed as a plain file.

## Models and setup

The model receives your task and whatever it reads in the repository. Check your Provider's data policy before using private code, especially with free models.

Anthropic models work too (also through a gateway): set `CLOUD_AGENT_PROVIDER=anthropic` and make the base URL the server's root (`/v1/messages` is added). Keep such settings in a separate file ending in `.env` (git ignores it) and pass `--env-file`.

A repository may provide `.cloud-agent/setup.sh`, which runs before the agent starts.

## When something goes wrong

Every step is logged in the Event log, and the code changes are saved after each one. If the Host is stopped or killed, the next start finishes the interrupted Tasks first, in a new Sandbox on the commit the work began from, with the changes restored. Installed packages and running processes are not kept; `.cloud-agent/setup.sh` runs again. A command that was running is not repeated: the agent is told it was interrupted.

A failing Provider or clone, a lost Sandbox or a stopped Host is retried at most twice (after 15 and 30 seconds), then the Task is **paused** with the reason. A refused key or an empty balance pauses it at once. After fixing the cause:

```bash
.venv/bin/python -m cloud_agent --resume TASK_ID
```

Running the command with no arguments only finishes interrupted Tasks. One process at a time may use an Event log. Beside `events.db`, DBOS keeps `events.db.dbos`.

## Web app

People sign in with their own GitHub account. Register a **GitHub OAuth App** (GitHub → Settings → Developer settings → OAuth Apps → New), with the callback `http://localhost:8080/auth/callback` (for a server, your real address plus `/auth/callback`), and put its id and secret in `.env`:

```
GITHUB_CLIENT_ID=...
GITHUB_CLIENT_SECRET=...
PUBLIC_URL=http://localhost:8080
BOOTSTRAP_EMAILS=you@example.com
```

`BOOTSTRAP_EMAILS` (comma separated) are the people who may sign in before anyone has invited them: use the email on your GitHub account. Everyone else needs an **Invite**: on the Invites page a Teammate adds the email of someone's GitHub account, and that person can then sign in the first time (no email is sent: tell them the address). An Invite also lets that person **watch** all of the inviter's Tasks, but not steer them, open their Sandboxes or pass the Invite on, and it works one way only. Removing an Invite ends the watching and nothing else: a person who has signed in stays a Teammate. A person nobody invited sees no trace of a Task (it answers "not found"). People and Invites are kept in `<db>.people`.

`ADMIN_EMAILS` (comma separated, the email on a GitHub account) names the Admins, who alone see **Host insights** (counts, health of what the Host depends on, and an estimate of spend, with a CSV export of daily figures). It is separate from `BOOTSTRAP_EMAILS`: being let in first does not make someone an Admin. A Task's own figures are seen only by its Owner.

**Alerts** go to Slack. `SLACK_ADMIN_WEBHOOK` is the Host's own incoming webhook, for the Admin's rules (an integration failing, slow Providers, storage filling, and so on), whose levels and windows the Admin edits on the Host insights page. Each Owner may add their own webhook in Settings (kept encrypted, with a test button) and choose which events about their own Tasks to hear of. A rule speaks after two bad checks in a row, once more when it recovers, and then keeps quiet for an hour unless things get worse. A message holds a kind, numbers and a link, never a Task's words, a repository or an email. On Monday from 8 in the morning the Admin's webhook also gets a weekly digest (Tasks, pull request outcomes, estimated spend per Task and per merged pull request, active Teammates, the integration that failed most); with no webhook set, none is sent.

**OTLP export** is off unless `OTLP_ENDPOINT` is set (an OpenTelemetry collector or vendor over HTTP; `OTLP_HEADERS` holds its credentials as `name=value` pairs). Every minute it sends the counters of the whole minutes since the last send, as delta sums of calls, seconds and amounts by integration, operation, target, outcome and error kind. It holds no Teammate and no content, because the store holds none.

**Failure log**: why things failed, kept 30 days on the Host. An error message is cleaned by a local filter (tokens, emails, paths, addresses, repository names) and then checked by one typed question to OpenRouter's Jev (`~typesafe/jev-latest`, using `CLOUD_AGENT_API_KEY` when `CLOUD_AGENT_BASE_URL` is OpenRouter): does the text still hold anything personal? Jev answers with a probability, never text. Without an OpenRouter key, a short call to the Provider of the person it happened to does the check. If the check cannot run or says yes, only the kind of error is kept. An Owner sees the failures of their own Tasks in the Task's insights; an Admin sees all of them, without Task links, on Host insights. Grafana receives the structured fields as logs, never the message. See ADR 0017.

```bash
.venv/bin/python -m cloud_agent --web 8080
```

To try the app on this machine with no GitHub at all, add `--dev-login`: the sign-in page then offers made-up people (barnamoy, alice, jim), and only barnamoy may enter before being invited (so you can try invites: sign in as barnamoy, invite `alice@example.test`, sign in as alice; jim is refused). It refuses to run anywhere but this machine, because it lets anyone be anybody.

The app listens on this machine only; put HTTPS in front of it (see Deploy below) and never expose the port any other way. A sign-in lasts 30 days or until the person signs out; sessions are kept in `<db>.sessions` (only a hash of each is stored). Only a Task's creator can continue it or send a follow-up. Connectors, Findings and Context items belong to a repository and are usable by anyone whose own GitHub token can read it.

## Deploy

From "I have a server and a domain" to "I can sign in": follow [deploy/CHECKLIST.md](deploy/CHECKLIST.md). In short, one EC2 instance with Docker, [deploy/Caddyfile](deploy/Caddyfile) for HTTPS in front of the app on `127.0.0.1:8080`, [deploy/cloud-agent.service](deploy/cloud-agent.service) to keep it running, a GitHub OAuth App whose callback is `https://<domain>/auth/callback`, and `--db /data/agent.db` so that everything the Host keeps (database, keys, sessions, Repository copies, the Context index) sits beside it on one EBS volume you snapshot. `PUBLIC_URL` sets the sign-in callback, secure cookies and the OAuth return address for Connectors. The server's own public IPv4 address (read from EC2's metadata, or `HOST_PUBLIC_IP`) is blocked for Sandboxes along with the private ranges.

The page is a Next.js + Tailwind app in `web/`, built to plain files in `cloud_agent/static/` (committed, so running needs only Python). After changing `web/`, run `cd web && npm run build`; for live editing, run the Python server on 8080 and `npm run dev` in `web/` (port 3000, proxies `/api`). Because Next.js puts small inline scripts in the page, the Content-Security-Policy allows inline scripts and styles from this origin; everything shown from the API is rendered as text, except the agent's replies, which are rendered as Markdown with raw HTML left as text.

Stop ends a queued or working Task before its next step (a model call or command already under way finishes first); it ends as `stopped`, with no pull request. A message is read before the next step: calls the agent had not yet run are skipped, and it answers with the message in view. Both are for the Task's creator only.

## Projects

A Project is a goal and the repositories it may work in. Make one from the sidebar, then start Tasks on its page: they are ordinary Tasks, listed together with their pull requests and (to the Owner) their estimated total cost. An invited person can watch a Project; only its creator can change it, archive it or start Tasks in it. Each Task joins a Track, new or existing: a Track's Tasks share one branch and one draft pull request and run one at a time, while other Tracks run beside them. A paused Task keeps its Track until it is continued, stopped or trashed. A Task can instead wait for another: it joins that Task's Track and starts only once it has committed or found nothing to change; after any other ending it stays held until that Task succeeds or you stop it. The Project page also has a conversation with a Coordinator: it reads the Project's repositories and Tasks with your Provider, and changes and starts nothing itself. It proposes Tasks, each with a brief, a Track and what it needs; you edit, start or dismiss them, and nothing runs before that. Once you have talked to it, it also takes a turn by itself when a Task of the Project ends or pauses, to say what happened and propose what next. When a Task of a Project ends without a result, the Project page asks you to retry or drop it: what needs it stays held until you answer, and dropping it drops those too. A Task in a Track can attach repositories: each gets the Track's branch and draft pull request when first changed. A Task can need work from two Tracks: it joins one, has the other merged in before it starts, and its pull request says which to merge first. Update on a Track merges the default branch into it, as does marking it ready: GitHub does it where it merges cleanly, and on a conflict a Task resolves it and pushes a merge commit. A Track's pull request stays a draft until you say the Track is done: Mark ready on the Project page, or approve the Coordinator's proposal to. Invited people can read it ([spec](docs/SPEC-projects.md), tickets in `.scratch/projects/`).

## Review mode

Tick *Review edits* when starting a Task (or switch it on and off while the Task works). The agent never waits: after each step that changes files, the page lists the edited files with lines added and removed, and says whether a file was written by the agent or by a command it ran. *Reject* puts that one file back as it was before the agent began (or removes it, if new), reruns the tests and tells the agent the result; *Accept* marks it reviewed. Edits nobody accepted stay in the work and are listed under "Not reviewed" in the pull request.

## Panes: files, editor, terminal

A Task's page has **Panes** (Files, Editor, Terminal, Browser, Changes, Background) that can be opened, dragged above, below or beside each other, resized and closed; the layout is remembered in your browser. All but Changes and Background work in the Task's Sandbox and are for the Task's creator only.

**Background commands**: a command of the agent's that is still running after 30 seconds, or when you send a message, carries on in the background while the agent goes on. It can check on it, wait for it or stop it, and is told when it ends. The Background pane lists these with their status and output; the Task's creator can stop one. Any still running when the work ends are stopped.

- **Files and Editor**: a file tree and a code editor (⌘S saves). Saving is refused if the file changed since you opened it. Files over 400,000 characters and binary files are not shown.
- **Terminal**: a shell in the Sandbox. The Host runs it with `docker exec` and carries it over a WebSocket that only the app's own page may open; no port is published for it.
- **VS Code** (code-server, with its own terminal) opens in a separate browser tab from the Editor pane. The Host passes the browser through at `/editor/<task>/` and signs in with a secret only it holds. The port is published on `127.0.0.1` only, and code-server's port forwarding (`/proxy/...`) is off. The editor and the app share an address, so someone who can already run code in the editor can act as its creator in the app; the creator is trusted with it.
- **Push my changes**: edits you make after a Task opened its pull request stay in the Sandbox until you press this, look at the diff and confirm. They are added as one commit whose message says it was not tested (the pull request's description is not changed). With attached repositories, only those with a pull request can be pushed this way. A follow-up starts a fresh Sandbox, and the page warns you first if you have unpushed edits.
- **Start Sandbox**: a Sandbox is removed after 30 minutes without use, and 90 minutes after it started at the latest. This button gives a Task at rest a new one with its latest code, without running the agent.

## Browser

The agent has a real browser (Chromium) in its Sandbox, with tools to open a page, click at a position, type, take a screenshot and read the page's text. A model that can see pictures (the Anthropic format) gets screenshots; any other model gets the page's text in their place. Only the three newest screenshots go back to the model with each request.

The **Browser** pane shows the Task's creator a live view (noVNC) through the Host at `/browser/<task>/`, with the page's address and a reload button; it can be opened in any live Sandbox. While the agent is working the view is read-only until you **Take over**, which makes the agent's browser tools answer "not run" until you hand it back. Screenshots are kept in the Task's Event log but are left out of what the web API streams. The VNC password is in the link, so it can appear in your browser history; it only has to keep other processes on this machine out. Chromium runs as root inside the Sandbox with its own sandbox off (as Docker requires without extra rights): the container's dropped capabilities and network block are what contain it. The view's port is published on `127.0.0.1` only, and the Sandbox's outbound block applies to the browser too: pages cannot reach the Host or your networks.

## Long Tasks

At the start of each stretch of work the agent reads the repository's `AGENTS.md` and `CLAUDE.md` (the first 20,000 characters of each) as notes: it follows them where they help, but they cannot override its rules or what you ask. When what the model would be sent grows past about 60,000 tokens (`loop.CONTEXT_CHARS`), the agent writes a summary of everything older than its last 8 replies, and that summary replaces those steps in what it is sent; your request is always kept, and a summary is itself summarised later. The Event log keeps every step in full. Summaries are the model's own words, so a detail it left out is gone from its view.

## Providers and keys

In the web app each person adds their own Providers (a name, Anthropic or OpenAI-compatible format, a model, an optional base URL and a key) and picks one for each Task. Keys are stored encrypted (Fernet) with a master key in `<db>.key` beside the database (mode 600), or in `CLOUD_AGENT_MASTER_KEY`; they are never listed, logged or given to a Sandbox. Keep that file out of any backup of the database, or the encryption protects nothing. A Task paused by a bad key or an empty balance can switch to another of its creator's Providers, then continue.

## Risky commands

A command that may destroy data or delete files that existed before the Task (`rm` of such files, `git reset --hard`, `git clean`, forced pushes, `DROP TABLE`, `find -delete`, and so on) waits for its creator to approve or reject it, in the web app or with `--approve TASK` / `--reject TASK`. Deleting files the agent created itself needs no approval. After 15 minutes without an answer the Task pauses and the request stays pending; answering a paused Task's request also continues it. Each person edits their own list of patterns on the page (regular expressions; the defaults apply until they save one). The list catches mistakes: an agent can still write code that deletes things, so this is not a security boundary.

## Queue

Up to 3 Tasks work at once, and separately up to 3 questions; the rest wait with the status `queued` and start as others end. Change the number with `--tasks-at-once N` (each Sandbox is heavy: 3 suits an 8 GB Mac with room to spare). `TaskService.submit(..., wait=False)` returns at once; the default waits for the Task to end.

## Time limits and follow-ups

A Sandbox is removed as soon as its Task stops working: when the pull request opens, or the Task pauses or fails. After 80 minutes nothing new is started: the agent writes a handoff note and the Task pauses. A Sandbox removes itself at 90 minutes whatever it is doing. `--resume TASK_ID` continues in a new Sandbox, with the changes and the note. There is no limit on the number of steps.

Ask for more work on an open pull request, which arrives as another commit on its branch:

```bash
.venv/bin/python -m cloud_agent --follow-up TASK_ID "Also handle negative numbers"
```

The follow-up starts from the branch as it is now, including commits other people added, measures test failures there afresh, and never overwrites those commits. Unpushed work left by an earlier follow-up is carried over if it still applies, and dropped, with the agent told, if it does not. It is refused once the pull request is closed or merged. Its description and test report go into the commit message; the pull request's own description is not updated. From the command line this works for GitHub repositories only.

A Task that ended without a pull request (failed, stopped, unfinished or with no changes) takes a follow-up too: a new Sandbox gets its conversation and saved file changes back, so the agent carries on instead of starting over.

## Testing rules

If the repository commits `.cloud-agent/test.sh`, that is its test command. Otherwise the agent names the command before it may write files. The Host runs it as a baseline. When the agent says it is done, the Host runs its Check tests, removes them, and runs the test command again. A pull request needs a pass, or only failures that already existed; these are listed in it. After 5 failed attempts the work is saved and can be opened as a draft.

The Host also blocks a pull request that deletes test files or leaves fewer tests than before, changes anything under `.cloud-agent/`, changes code in a repository that has unit tests without adding to or editing a test, or adds unit tests to a repository that has none. A repository with test files cannot be declared as having none.

Limits: failing tests are recognised by name in unittest, pytest, `go test`, TAP and Jest output, and any other failing output blocks, as do timed-out, killed, fail-fast and build-failed runs. Test files and test cases are recognised by common naming patterns, so a weakened or skipped test can slip through, and editing a test counts as covering a change. Without `.cloud-agent/test.sh` the agent's choice of command is trusted, and the pull request says so. An already failing test that belongs to the task must be named by the agent.

## Test

```bash
.venv/bin/python -m unittest
```

The Docker tests are skipped until the image exists. They need internet access.

## Sandbox safety

Sandboxes see none of the Host's files, reach the internet, and cannot reach the Host or private networks. `--sandbox local` has **no isolation**: use it only with scripts you have read.

## Several repositories

A Task has a primary repository and up to four attached ones, all of one owner and all writable. Each is cloned into its own folder of the Sandbox (a lone repository stays at the root), has its own tests, baseline and test report, and gets its own pull request if it changed. Pull requests open as soon as their repository is ready; one that GitHub refuses for a reason the code can fix goes back to the agent (five rounds per repository, then `unfinished`), and one no code change can fix (GitHub refusing the person's token) pauses the Task. With two or more, each description lists the others.

Work always starts from the newest code. A follow-up on an open pull request continues its branch; on a merged one it starts from the latest default branch on a new branch (`agent/<task>-2`); on a closed one it does the same with the closed pull request's changes applied on top. Comments on the pull request (conversation, review, commit) are read for open and closed ones and given to the agent as quoted text, never as instructions: in a private repository everyone's except bots', in a public one only owners', members' and collaborators'. Before a pull request is made, the repository's head is compared with the commit the work started from; if it moved, the attempt starts again from the new head, and changes that no longer apply are dropped and redone by the agent. Not tried against real GitHub: the comment and pull request state calls.

## The pages

The web app is a dark interface in the style of the Claude Code desktop app: a sidebar with **Tasks**, **Ask**, **Review** and **Automations**, and a *Recent* list grouped by each Task's primary repository, with pinned Tasks on top (search, sort by created or last updated, pin, an unread dot, a status line such as "Working" or "PR is ready · 12").

- **Home**: the composer (request, repository, model, review edits) and a *Get started* checklist worked out from what exists.
- **Task**: the conversation, with the agent's replies as Markdown and each step as a line that expands; beside it the Panes described above. Changes shows a diff per file (*Mark as viewed*). On a narrow screen one of them is shown at a time. The web app is built with `cd web && npm run build`.
- **Branches** (a pane of a Task): the commit graph of every branch on GitHub (up to 60), whoever made it, marking the one this Task works on. The composer lists the repositories the signed-in person's token reaches (`/api/repos?q=` filters by name) and the primary one's pushed branches (a typed field if GitHub cannot be asked). *From branch* starts a Task on a pushed branch, anyone's. Its work then either arrives as a pull request into that branch (the default) or, if you choose *commit to the branch*, as commits on the branch itself: never forced, never the default branch, redone on top if someone pushes meanwhile. To build on another Task, pick its `agent/…` branch.
- **Ask**: a question about a repository, answered from the latest default branch without a Sandbox (ADR 0013). The agent can only list, search and read files, so nothing is run or changed; the answer's conversation names the commit it read, and takes follow-up questions. Questions have their own queue and do not wait behind coding Tasks. The Host keeps one bare copy of each GitHub repository in `<db>.repos/`, shared with coding Tasks, which fetches only what is new; delete the folder to free the space.
- **Review**: the pull requests the agent opened, grouped, with lines added and removed; paste any pull request URL to open it.
- **Automations**: a request that starts a Task every hour, day or week as you. Schedules are checked every 30 seconds while the server runs with `keep` (the web app); one missed while it was down runs once when it comes back, not once per missed period.

Not built, because nothing stands behind them here: Wiki, onboarding, organizations, accounts beyond a GitHub sign-in, voice prompts.
