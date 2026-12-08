# Cloud coding agent

Hand it a repository and a task, and get a pull request. Design: [docs/SPEC.md](docs/SPEC.md), terms: [GLOSSARY.md](GLOSSARY.md), decisions: [docs/adr/](docs/adr/), work: `.scratch/cloud-agent/issues/`.

## Status

Done: tickets 01 (core flow), 02 (real model, OpenAI-compatible), 03 (Docker Sandbox), 04 (real pull requests), 05 (testing rules), 06 (surviving crashes) and 07 (time limits and follow-ups) 08 (queue) 09 (web app: submit and watch) 10 (stop and messages) 11 (choose a provider) and 12 (risky command approval).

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

For real pull requests, register a GitHub App with the repository permissions **Contents: read and write** and **Pull requests: read and write** (no webhook), generate a private key, and install the App on the repositories it may work on. Put the App ID and the key's path (relative to `.env`) in `.env`, keep the key out of git, and name the repository as `owner/name`:

```bash
.venv/bin/python -m cloud_agent owner/name "Fix the typo in the README"
```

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

```bash
.venv/bin/python -m cloud_agent --web 8080
tailscale serve --bg 8080
```

The app listens on this machine only; `tailscale serve` puts it on your tailnet and adds the `Tailscale-User-Login` header, which is the only identity there is (no app password). To try it on this machine without Tailscale, add `--dev-user NAME` (everyone is then that person: never use it with `tailscale serve`). Never expose the port any other way: anyone who can reach it directly could claim to be anyone. Teammates open the page, submit `owner/name` plus a request, and watch the steps; anyone on the tailnet may watch any Task, but only its creator can continue it or send a follow-up. Only GitHub repositories can be submitted there (a path on this machine could be read out through the Sandbox).

The page is a Next.js + Tailwind app in `web/`, built to plain files in `cloud_agent/static/` (committed, so running needs only Python). After changing `web/`, run `cd web && npm run build`; for live editing, run the Python server on 8080 and `npm run dev` in `web/` (port 3000, proxies `/api`). Because Next.js puts small inline scripts in the page, the Content-Security-Policy allows inline scripts and styles from this origin; everything shown from the API is rendered as text, except the agent's replies, which are rendered as Markdown with raw HTML left as text.

Stop ends a queued or working Task before its next step (a model call or command already under way finishes first); it ends as `stopped`, with no pull request. A message is read before the next step: calls the agent had not yet run are skipped, and it answers with the message in view. Both are for the Task's creator only.

## Review mode

Tick *Review edits* when starting a Task (or switch it on and off while the Task works). The agent never waits: after each step that changes files, the page lists the edited files with lines added and removed, and says whether a file was written by the agent or by a command it ran. *Reject* puts that one file back as it was before the agent began (or removes it, if new), reruns the tests and tells the agent the result; *Accept* marks it reviewed. Edits nobody accepted stay in the work and are listed under "Not reviewed" in the pull request.

## Panes: files, editor, terminal

A Task's page has **Panes** (Files, Editor, Terminal, Browser, Changes) that can be opened, dragged above, below or beside each other, resized and closed; the layout is remembered in your browser. All but Changes work in the Task's Sandbox and are for the Task's creator only.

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

Up to 3 Tasks work at once; the rest wait with the status `queued` and start as others end. Change the number with `--tasks-at-once N` (each Sandbox is heavy: 3 suits an 8 GB Mac with room to spare). `TaskService.submit(..., wait=False)` returns at once; the default waits for the Task to end.

## Time limits and follow-ups

A Sandbox is removed as soon as its Task stops working: when the pull request opens, or the Task pauses or fails. After 80 minutes nothing new is started: the agent writes a handoff note and the Task pauses. A Sandbox removes itself at 90 minutes whatever it is doing. `--resume TASK_ID` continues in a new Sandbox, with the changes and the note. There is no limit on the number of steps.

Ask for more work on an open pull request, which arrives as another commit on its branch:

```bash
.venv/bin/python -m cloud_agent --follow-up TASK_ID "Also handle negative numbers"
```

The follow-up starts from the branch as it is now, including commits other people added, measures test failures there afresh, and never overwrites those commits. Unpushed work left by an earlier follow-up is carried over if it still applies, and dropped, with the agent told, if it does not. It is refused once the pull request is closed or merged. Its description and test report go into the commit message; the pull request's own description is not updated. From the command line this works for GitHub repositories only.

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

A Task has a primary repository and up to four attached ones, all of one owner and all writable. Each is cloned into its own folder of the Sandbox (a lone repository stays at the root), has its own tests, baseline and test report, and gets its own pull request if it changed. Pull requests open as soon as their repository is ready; one that GitHub refuses for a reason the code can fix goes back to the agent (five rounds per repository, then `unfinished`), and one no code change can fix (auth, no App installation) pauses the Task. With two or more, each description lists the others.

Work always starts from the newest code. A follow-up on an open pull request continues its branch; on a merged one it starts from the latest default branch on a new branch (`agent/<task>-2`); on a closed one it does the same with the closed pull request's changes applied on top. Comments on the pull request (conversation, review, commit) are read for open and closed ones and given to the agent as quoted text, never as instructions: in a private repository everyone's except bots', in a public one only owners', members' and collaborators'. Before a pull request is made, the repository's head is compared with the commit the work started from; if it moved, the attempt starts again from the new head, and changes that no longer apply are dropped and redone by the agent. Not tried against real GitHub: the comment and pull request state calls.

## The pages

The web app is a dark interface in the style of the Claude Code desktop app: a sidebar with **Tasks**, **Ask**, **Review** and **Automations**, and a *Recent* list grouped by each Task's primary repository, with pinned Tasks on top (search, sort by created or last updated, pin, an unread dot, a status line such as "Working" or "PR is ready · 12").

- **Home**: the composer (request, repository, model, review edits) and a *Get started* checklist worked out from what exists.
- **Task**: the conversation, with the agent's replies as Markdown and each step as a line that expands; beside it the Panes described above. Changes shows a diff per file (*Mark as viewed*). On a narrow screen one of them is shown at a time. The web app is built with `cd web && npm run build`.
- **Ask**: a question about a repository. The agent may read and run commands but gets no tool that writes, and whatever it changes is thrown away: the Task ends `answered`, with no pull request.
- **Review**: the pull requests the agent opened, grouped, with lines added and removed; paste any pull request URL to open it.
- **Automations**: a request that starts a Task every hour, day or week as you. Schedules are checked every 30 seconds while the server runs with `keep` (the web app); one missed while it was down runs once when it comes back, not once per missed period.

Not built, because nothing stands behind them here: Wiki, onboarding, organizations, login (Tailscale is the login), voice prompts.
