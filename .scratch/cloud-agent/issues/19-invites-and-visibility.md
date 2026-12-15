# 19: Invites and who can see what

**What to build:** Teammates invite others by email; invites decide who may enter the first time and who can watch whose Tasks.

**Blocked by:** 18

**Status:** done (Connectors, Findings and Context items are still per repository and visible to everyone signed in: ticket 20 decides; direct opens of a stranger's editor, terminal and browser say "not found", not "forbidden")

- [x] Entry rule: a first sign-in needs a verified email that matches a pending Invite or is in `BOOTSTRAP_EMAILS`; afterwards the person is a Teammate for good, whatever happens to invites
- [x] Invites stored (inviter, email lower-cased, time); an Invite to someone who has not signed in waits and is active when a verified email matches; duplicates ignored; a person cannot invite themselves
- [x] An Invites page: invite by email, remove, and two lists, "I invited" and "invited me"
- [x] Visibility: Task list, Task, event stream and Changes show a Task only to its Owner and people the Owner invited; everyone else gets "not found", not "forbidden"
- [x] All controls stay Owner-only: stop, message, approve, continue, panes, Push my changes, Start Sandbox, editor, terminal, browser, Providers, risky list; an invited watcher sees none of them
- [x] Not passed on: Alice inviting Jim gives Jim nothing of Barnamoy's; Barnamoy inviting Alice gives Barnamoy nothing of Alice's
- [x] Removing an Invite hides the Tasks again at once, and changes nothing else about the removed person
- [x] Tests: stranger refused, bootstrap email let in, pending Invite activates, watch yes and control no, one-way, not transitive, removal
- [x] Glossary and README updated
