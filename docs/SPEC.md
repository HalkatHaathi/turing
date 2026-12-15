# Spec: cloud coding agent, version 1

Status: ready-for-agent. Tickets live in `.scratch/cloud-agent/issues/`; not published to an issue tracker.

## Problem Statement

A small team wants to hand a coding task to an agent that works unattended on a remote machine and returns a pull request, as Devin or Claude Code on the web do. They want control over how that agent works, their own choice of **Provider**, and no budget beyond model usage.

## Solution

A **Teammate** submits a **Task** (a GitHub repository and a plain-text request) to a service on the **Host**. Our own **Agent loop** works in a **Sandbox**, verifies the work with tests, and opens a pull request. People follow and steer it in a **Live view**. Every Task keeps an **Event log** and **Checkpoints**, so it survives crashes and time limits.

## User Stories

### Access and Providers
1. As a Teammate, I want to reach the Host from another network, so that I can use the agent without being on the owner's Wi-Fi.
2. As a Teammate, I want to be recognised by my Tailscale identity, so that I never type an app password. _(Replaced by GitHub sign-in: see [SPEC-cloud.md](SPEC-cloud.md).)_
3. As the Host owner, I want only people with Tailscale access to my machine to connect, so that strangers cannot use our keys or computer.
4. As a person, I want to choose an Anthropic or OpenAI-compatible Provider, so that I can use the model I prefer.
5. As a person, I want to set a base URL, so that I can use routers or local model servers.
6. As a person, I want my API key stored encrypted and kept out of the Sandbox, so that repository code cannot read it.
7. As the Host owner, I want to connect repositories through a GitHub App, so that access can grow without being rebuilt. _(Replaced by each person's GitHub login: see [SPEC-cloud.md](SPEC-cloud.md).)_
50. As the Host owner, I want Sandboxes unable to reach my computer or local network while keeping internet access, so that untrusted code cannot touch my own services.

### Tasks
8. As a person, I want to submit a repository and a plain-text request, so that the agent can start working.
9. As a person, I want the repository's setup script (`.cloud-agent/setup.sh`) run in a Sandbox with Python and Node, so that the project works before the agent changes it.
10. As a person, I want the agent to read `AGENTS.md` or `CLAUDE.md`, so that it follows the repository's conventions.
11. As a person, I want up to 3 Tasks to run at once and the rest to queue, so that parallel work does not overload the Host.
12. As a person, I want to see every Teammate's Tasks, so that we know what is in progress.
13. As a Task creator, I want to be the only one who can steer or approve it, so that others cannot spend my API key.

### Live view and steering
14. As a person, I want a stream of the agent's messages and steps, so that I know what it is doing.
15. As a person, I want to see diffs with a **Change summary** for each file, so that I understand what changed and why.
16. As a Task creator, I want an editor and terminal on the Sandbox, so that I can inspect and edit the work.
17. As a person, I want to watch the agent's browser, so that I can see how a web app behaves.
18. As a Task creator, I want to take over that browser, so that I can try something myself or unblock the agent.
19. As a person, I want the agent to use page text when my model cannot read images, so that browser checks still work.
20. As a Task creator, I want to send a message that is read before the next step, so that I can redirect the agent.
21. As a Task creator, I want to stop a Task, so that I can end wasted work.

### Approvals
22. As a Task creator, I want to switch between **Review mode** and **Auto mode** during a Task, so that I choose how closely to supervise.
23. As a reviewer in Review mode, I want to approve or reject each edit while the agent keeps working, so that review does not stall it.
24. As a reviewer, I want rejection to revert the edit and rerun tests, so that the result stays verified.
25. As a reviewer, I want unreviewed edits kept and listed in the pull request, so that I know what nobody looked at.
26. As a Task creator, I want to see and revert files changed by commands, so that no change slips past review.
27. As a Task creator, I want every **Risky command** to wait for my approval in both modes, so that nothing is destroyed unasked.
28. As a Task creator, I want the agent to delete files it created without asking, so that cleanup does not pause work.
29. As a person, I want to edit the Risky command list, so that it fits our projects.

### Testing and pull requests
30. As a person, I want tests run before any change, so that **Pre-existing failures** are known.
31. As a reviewer, I want Pre-existing failures listed and left alone, so that unrelated breakage neither blocks nor widens a Task.
32. As a person, I want the agent to iterate until every feature-related test passes and nothing that passed before fails, so that a pull request means working code.
33. As a person, I want the agent to write **Check tests** and remove them, so that proof does not clutter the repository.
34. As a reviewer, I want **Delivered tests** when the repository already has unit tests, so that the change stays covered.
35. As a reviewer of a repository without tests, I want the pull request to say what was verified and how, so that I can judge it.
36. As a Task creator, I want an explanation and saved work when the tests cannot pass, so that nothing is lost.
37. As a Task creator, I want to open a draft pull request myself in that case, so that I can finish by hand.
38. As a Task creator, I want follow-up messages to add commits to the same pull request, so that I can ask for changes.

### Lifetime, recovery and cost
39. As the Host owner, I want idle Sandboxes shut down after 30 minutes, including after a pull request or an unanswered approval, so that the Host's resources are freed.
40. As the Host owner, I want a 90-minute maximum per Sandbox, so that a stuck agent stops.
41. As a Task creator, I want a handoff note and Checkpoint at 80 minutes, so that the next run knows what remains.
42. As a Task creator, I want to press "Continue" for a fresh Sandbox, so that long Tasks can finish.
43. As a Task creator, I want a follow-up after shutdown to resume from the pull request branch and Event log, so that context is kept.
44. As a Task creator, I want automatic resumption after Provider, Sandbox or Host failures, at most twice, so that brief faults need no action.
45. As a Task creator, I want a paused Task to show why, so that I can fix the cause.
46. As a Task creator, I want a bad key or empty balance to pause at once and to be able to switch Provider, so that retries are not wasted.
47. As a person, I want interrupted commands checked and not blindly rerun, so that nothing happens twice.
48. As the Host owner, I want to change how many Tasks run at once, so that my computer stays usable.
49. As a person, I want older steps summarised when the model context fills, so that long Tasks keep working.

## Implementation Decisions

- Written in Python. We write the Agent loop ourselves.
- The Agent loop runs on the Host and sends only file edits and commands to the Sandbox.
- The service runs on the Host; each Sandbox is a Docker container on the Host with none of the Host's files mounted; Teammates connect over Tailscale.
- Modules: Task service (the one public interface: submit, steer, approve, continue, read events), Agent loop, Provider adapters (two API formats), Sandbox adapter, GitHub adapter, Event log, web app.
- The Event log is append-only and is the source of truth for the Live view, recovery and context summaries.
- Code changes are saved to the Host after each step. A Checkpoint is those changes plus the Event log. Installed packages, running processes, browser sessions and local database contents are not kept.
- DBOS restarts interrupted Tasks and handles the queue and time limits. A command is recorded as started before it runs.
- Clone, push and pull request happen from the Host with the Task Owner's own GitHub token. GitHub credentials and Provider keys never enter a Sandbox.
- Editor and terminal are `code-server`, served through the Host with no separate password; the underlying Sandbox address must not be usable without a Host-held secret.
- In Review mode, edits are written immediately and approval is not blocking. Risky commands block.
- Risky means destroying data or deleting anything that existed before the Task. The list is editable and catches mistakes; it is not a security boundary.
- Sandboxes have open internet access and no route to the Host or to private networks (including the local network and Tailscale addresses). IPv6 is off, and they use public DNS resolvers. The rules are set from outside the Sandbox, which has no right to change them.
- No per-task token limit. Nothing is remembered between Tasks.
- A committed `.cloud-agent/test.sh` sets the test command; otherwise the agent declares it before it may write files, and the pull request says the agent chose it. The Host runs it before and after. Failures are compared by test name (unittest, pytest, `go test`, TAP, Jest); other failing output blocks, as do runs that were cut short. The agent names already failing tests that the Task must fix.
- Check tests are registered with their own command; the Host runs and removes them.
- The Host blocks: removed tests or test files, changes under `.cloud-agent/`, code changes without a test change in a repository that has unit tests, new unit tests in one that has none, and declaring no tests when test files exist. Test recognition is by naming patterns.
- After 5 failed attempts the Task ends unfinished with its work saved and a draft pull request on offer.

- Until the editor and terminal exist, a Sandbox is removed as soon as its Task stops working; then it is kept for up to 30 idle minutes. There is no step cap, only the time limit.
- A follow-up starts from the pull request branch and adds one commit to it, never overwriting others.

## Testing Decisions

- A good test drives a Task from outside and asserts on what a person or GitHub would see: events, Task state, the pull request. It does not assert on internal calls or prompts.
- **Seam:** the Task service interface, with fakes only for the three external systems: Provider (scripted replies), Sandbox (a local temporary directory) and GitHub (records pushes and pull requests). The Event log and DBOS run for real.
- Through that seam: the core flow, testing rules, Risky command blocking, review rejection, time limits (with a controllable clock), resume after a killed process, and queueing.
- A manual smoke run against real Docker, GitHub and a Provider covers what fakes cannot, including the Live view.
- The Docker Sandbox is additionally tested for real, through the same interface or directly for isolation; those tests are skipped when Docker or the image is missing.

## Out of Scope

Cross-task memory, reacting to GitHub review comments, Slack or other triggers, per-task token limits, a cloud-hosted service, billing or customers outside the team, a desktop view beyond the browser.

## Further Notes

Terms are in the glossary and reasons in the decision records.

Build order, each stage ending in something that runs:

1. Thin path: command line, one Provider format (OpenAI-compatible first), Sandbox, Agent loop, Event log, pull request.
2. Testing rules.
3. Recovery: DBOS, Checkpoints, time limits, queue.
4. Web app: Tailscale identity, Task list, step stream, stop and message, second Provider format, encrypted keys.
5. Approvals: Risky commands, Review mode, Change summaries.
6. Workspace: editor, terminal, browser.

To verify early: publishing container ports to the Host only; DBOS behaviour for a step interrupted midway; Tailscale identity headers; how many Sandboxes the Host's memory can carry.
