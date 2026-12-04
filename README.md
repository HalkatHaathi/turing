# Cloud coding agent

Hand it a repository and a task, and get a pull request. Design: [docs/SPEC.md](docs/SPEC.md), terms: [GLOSSARY.md](GLOSSARY.md), decisions: [docs/adr/](docs/adr/), work: `.scratch/cloud-agent/issues/`.

## Status

Done: tickets 01 (core flow), 03 (Docker Sandbox) and 05 (testing rules). There is no real model or GitHub yet: replies are scripted and pull requests are only recorded.

## Run

Needs Python 3.13, git and a running Docker (for example `colima start`). No Python packages are required yet. The first run builds the Sandbox image, which downloads packages.

```bash
python3.13 -m venv .venv
```

```bash
.venv/bin/python -m cloud_agent /path/to/a/git/repo "Say hello" --script smoke/docker-replies.json
```

A repository may provide `.cloud-agent/setup.sh`, which runs before the agent starts.

## Testing rules

The agent names the repository's test command before it may write files, and the Host runs it as a baseline. When the agent says it is done, the Host runs its Check tests, removes them, and runs the test command again. A pull request needs a pass, or only failures that already existed; these are listed in it. After 5 failed attempts the work is saved and can be opened as a draft.

Limits: failing tests are recognised by name in unittest, pytest, `go test` and TAP output, and any other failing output blocks, as do timed-out, killed, fail-fast and build-failed runs. The Host trusts the command the agent names, including that there are no tests, and does not notice tests the agent deletes, so read the pull request. An already failing test that belongs to the task must be named by the agent. Whether Delivered tests are added is left to the agent.

## Test

```bash
.venv/bin/python -m unittest
```

The Docker tests are skipped until the image exists. They need internet access.

## Sandbox safety

Sandboxes see none of the Host's files, reach the internet, and cannot reach the Host or private networks. `--sandbox local` has **no isolation**: use it only with scripts you have read.
