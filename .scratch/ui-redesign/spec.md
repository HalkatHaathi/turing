# Spec: Live view redesign

Status: ready-for-agent. Replaces the editor and Live view parts of `docs/SPEC.md`.

## Problem Statement

The Live view is hard to use. The editor is an unstyled VS Code squeezed into half the screen, the agent's replies show raw Markdown, every step is a large card, and there is no file tree, terminal or browser that can be arranged side by side.

## Solution

A dark interface modelled on the Claude Code desktop app: a Task sidebar, the conversation, and **Panes** (Files, Editor, Terminal, Browser, Changes) that a person drags above, below or beside each other.

## User Stories

1. As a person, I want one consistent warm dark theme on every screen, so that the app reads as one product.
2. As a person, I want the app to say "Task" everywhere, so that its words match what we mean.
3. As a person, I want a Task sidebar with status icons, search, sort and pinning, so that I find work quickly.
4. As a person, I want the agent's replies rendered as Markdown with highlighted code, so that I can read them.
5. As a person, I want each step as a one-line row with an icon that expands to its command and output, so that I can scan what happened.
6. As a reviewer, I want to accept or reject an edit from its row, so that Review mode still works.
7. As a Task creator, I want a Risky command to stand out with Approve and Reject, so that I cannot miss it.
8. As a person, I want to open and close each Pane from the Task header, so that I see only what I need.
9. As a person, I want to drag a Pane above, below or beside another, so that I arrange my own workspace.
10. As a person, I want Panes dropped on each other to become tabs, so that they share space.
11. As a person, I want to resize Panes and the conversation, so that the important part is large.
12. As a person, I want my layout remembered, so that I set it up once.
13. As a person on a narrow screen, I want to switch between the conversation and one Pane, so that the app still works.
14. As a Task creator, I want a file tree with folder and file icons, so that I can explore the code.
15. As a Task creator, I want a click on a file to open it in the Editor with highlighting, so that I can read it.
16. As a Task creator with Attached repositories, I want each as a top folder, so that I can tell them apart.
17. As a Task creator, I want several files open as tabs, so that I can compare them.
18. As a Task creator, I want to edit and save a file, so that I can make a Hand edit.
19. As a Task creator, I want a warning when a file changed since I opened it, so that I never overwrite the agent's work.
20. As a Task creator, I want binary and very large files named as such, so that the Editor never shows garbage.
21. As a Task creator, I want to open full VS Code in its own browser tab, so that I keep its features.
22. As a Task creator, I want a real shell in the Sandbox, so that I can run commands myself.
23. As a Task creator, I want the terminal to follow the Pane's size, so that output wraps correctly.
24. As a Task creator, I want the browser in a frame showing its address, with reload and take over, so that I know what I am looking at.
25. As a Task creator, I want to open the browser even if the agent never did, so that I can try the app myself.
26. As a person, I want the Changes Pane with per-file diffs and "Mark as viewed", so that I can review the work.
27. As a Task creator, I want "Start Sandbox" when mine was removed, so that I can look at the code again.
28. As a Task creator, I want that button to say what will not come back, so that I am not surprised.
29. As a Task creator, I want to see my unpushed Hand edits and "Push my changes", so that they reach the pull request.
30. As a Task creator, I want to see exactly what will be pushed first, so that nothing unexpected is sent.
31. As a reviewer on GitHub, I want the commit of pushed Hand edits marked as untested, so that I review them with care.
32. As a Task creator, I want a warning before a follow-up discards unpushed Hand edits, so that I do not lose them.
33. As a Teammate who did not create a Task, I want to follow it but be told why files and terminal are closed to me, so that I am not confused.
34. As a person, I want Home, Ask, Review, Automations and Settings restyled to match, with nothing removed.
35. As a keyboard user, I want visible focus and labelled controls, so that the app stays accessible.

## Implementation Decisions

- The web app stays a static Next.js export served by the Python Host. See ADR 0008 and 0009.
- Libraries added: a docking layout (dockview), a code editor (CodeMirror), a terminal screen (xterm.js), Markdown rendering. Icons stay lucide.
- The Worklog tab and PR tab go away: steps live in the conversation, pull requests in the Task header.
- Files: the Task service gains list, read and write, creator only, using the Sandbox's existing run, read and write. Paths are relative to the Task's root; escapes are refused. Reading returns a version; writing with a stale version is refused. Size limit applies; binary content is not returned.
- Terminal: the Host runs a shell on a pseudo-terminal inside the Sandbox (`docker exec`) and carries it over a WebSocket of its own, for the creator and from the app's own page only. No port, password or image change. (Replaces the ttyd server first planned here.)
- Browser: available for any live Sandbox; the Sandbox adapter reports the current address and reloads. While the agent is working, reload works only once the person has taken over.
- Any use of files, terminal or browser counts as use for the 30-minute idle limit. The 90-minute maximum is unchanged.
- Start Sandbox: only for a Task at rest. It checks out code as ADR 0007 says, applies saved changes and runs the setup script, without starting the Agent loop. If saved changes no longer apply, it says so.
- Push my changes: only for a Task at rest with an open pull request. It pushes the difference between the Sandbox and the pull request branch as one new commit, refused if the branch moved since the Sandbox was made or the changes touch what the setup script changed. It is recorded in the Event log.
- Hand edits made while the agent is working become part of the Task's changes, as today.

## Testing Decisions

- Tests assert what a person or GitHub would see: HTTP replies, Event log, pushes.
- **Seam:** the existing one, the web server over the Task service with the scripted Provider, local Sandbox and recording GitHub, as in `test_web` and `test_editor`.
- Through it: file access and its refusals, stale writes, the terminal route's checks, browser availability, Start Sandbox, Push my changes.
- No frontend test runner is added. The UI is checked by type check, build and a walk through the real app.
- A manual run against Docker covers the terminal and browser.

## Out of Scope

- Light theme; special phone design.
- Creating, renaming, moving or deleting files from the tree (use the terminal).
- Search across files, language servers, autocomplete (use VS Code).
- Several terminals at once.
- Typing an address in the browser frame (type in the browser itself after taking over).
