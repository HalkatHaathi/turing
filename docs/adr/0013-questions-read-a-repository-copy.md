# Questions read a Repository copy on the Host, without a Sandbox

Answering a Question took about as long to set up as a coding Task: one measured Question spent 39 of its 52 seconds before the first model call, making a Sandbox and cloning. The Host now keeps one Repository copy per repository, shared by Teammates, and fetches only what is new. A Question checks GitHub, then reads and searches the default branch in that copy and names the commit it used. It runs no commands, so nothing from the repository is executed and no Sandbox is needed. Each coding Task still gets its own Sandbox, filled from the Repository copy. Tasks do not see each other's unmerged work, as in Claude Code cloud sessions and Devin: to build on it, follow up in the same Task, or start a Task from its pushed branch. Questions have their own queue limit, so they do not wait behind coding Tasks.

## Considered Options

A shared Sandbox per repository would only be a place to search files, at the cost of a running container to refresh and reset. A search index (full text, or embeddings as in ADR 0010) has to be built and kept current; embeddings were estimated at hours for the first build of a large repository, and `git grep` took under a second on one. Sharing one Sandbox between coding Tasks was rejected: they would overwrite each other's files and installed packages.

## Consequences

Repository content is now handled on the Host, so the copy must only ever be read through Git, never checked out and run, and symbolic links must not be followed out of it. A Question cannot run tests, use a terminal or browser, see a Task's unpushed changes, or back a Finding with a command.
