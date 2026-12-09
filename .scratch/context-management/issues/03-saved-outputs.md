# 03: Long outputs are saved and can be fetched

**What to build:** Long output is shown shortened, kept whole on the Host, and the agent can fetch the rest.

**Blocked by:** None (can start immediately)

**Status:** done

**Spec:** `../spec.md`, stories 48

- [x] Output over 20,000 characters is cut in context and says how to fetch the rest
- [x] The whole output, up to 1 MB, is saved on the Host
- [x] `fetch_output` returns a chosen part of it, only for the same Task
- [x] Still works after a resume in a new Sandbox

Notes: the 1 MB limit is counted in characters. A part is fetched by character position. Saved outputs are compressed and limited (added after the ticket): 30 days from the Task's last activity, 50 MB a Task, 1 GB for the Host, set by `--output-days`, `--output-task-mb`, `--output-host-mb`. Freed space inside the database is reused; the file itself does not shrink.
