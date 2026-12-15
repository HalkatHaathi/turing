# GitHub access goes through each Teammate's own GitHub login

A Teammate signs in with GitHub (an OAuth App, scopes `repo` and `user:email`), and that person's token clones, pushes and opens pull requests, so pull requests are authored by them. The token is kept encrypted on the **Host** and never enters a **Sandbox**. We chose this because the **Host** is now a cloud server that only invited people reach, and "which repositories may this person use" is answered by GitHub for that person, not by where an App happens to be installed.

## Considered Options

A GitHub App (ADR 0004, now removed) kept one bot identity and fine-grained permissions, but its installation list is the same for everyone: any signed-in person could submit any repository the App was installed on. We dropped it because a per-person check was needed anyway.

## Consequences

The `repo` scope is broad: a leaked token reads and writes all of that person's private repositories, so tokens are encrypted and only ever used for that person's own Tasks. Organisations that restrict OAuth Apps need an owner to approve this one.
