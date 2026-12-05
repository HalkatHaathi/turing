# Cloud coding agent

Hand it a repository and a task, and get a pull request. Design: [docs/SPEC.md](docs/SPEC.md), terms: [GLOSSARY.md](GLOSSARY.md), decisions: [docs/adr/](docs/adr/), work: `.scratch/cloud-agent/issues/`.

## Status

Done: tickets 01 (core flow), 02 (real model, OpenAI-compatible), 03 (Docker Sandbox), 04 (real pull requests) and 05 (testing rules).

## Run

Needs Python 3.13, git, openssl and a running Docker (for example `colima start`). No Python packages are required yet. The first run builds the Sandbox image, which downloads packages.

```bash
python3.13 -m venv .venv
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

The Host clones and pushes with a short-lived token limited to that one repository. Neither the token nor the key enters the Sandbox. If pushing or opening the pull request fails, the work is saved and can be opened again as a draft. The agent pushes to its own `agent/<task>` branch and never merges. The App's write permission would allow more, so protect your default branch with a ruleset. GitHub Actions may run on a pushed branch, with the repository's secrets, before anyone has reviewed the code: check your workflows' triggers. Git LFS is not supported: a new file matching an LFS pattern is committed as a plain file.

## Models and setup

The model receives your task and whatever it reads in the repository. Check your Provider's data policy before using private code, especially with free models.

A repository may provide `.cloud-agent/setup.sh`, which runs before the agent starts.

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
