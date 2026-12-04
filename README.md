# Cloud coding agent

Hand it a repository and a task, and get a pull request. Design: [docs/SPEC.md](docs/SPEC.md), terms: [GLOSSARY.md](GLOSSARY.md), decisions: [docs/adr/](docs/adr/), work: `.scratch/cloud-agent/issues/`.

## Status

Done: tickets 01 (core flow) and 03 (Docker Sandbox). There is no real model or GitHub yet: replies are scripted and pull requests are only recorded.

## Run

Needs Python 3.13, git and a running Docker (for example `colima start`). No Python packages are required yet. The first run builds the Sandbox image, which downloads packages.

```bash
python3.13 -m venv .venv
```

```bash
.venv/bin/python -m cloud_agent /path/to/a/git/repo "Say hello" --script smoke/docker-replies.json
```

A repository may provide `.cloud-agent/setup.sh`, which runs before the agent starts.

## Test

```bash
.venv/bin/python -m unittest
```

The Docker tests are skipped until the image exists. They need internet access.

## Sandbox safety

Sandboxes see none of the Host's files, reach the internet, and cannot reach the Host or private networks. `--sandbox local` has **no isolation**: use it only with scripts you have read.
