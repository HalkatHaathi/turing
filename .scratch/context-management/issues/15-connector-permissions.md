# 15: Allow without asking, and call history

**What to build:** The person who connected controls which tools run unasked and sees what was done in their name.

**Blocked by:** 14

**Status:** done

**Spec:** `../spec.md`, stories 42, 44, 45

- [x] Only that person can mark a tool, and only marked tools skip approval
- [x] A change to a tool's name, description or input schema removes the mark
- [x] Each call is listed with its Task and the Teammate who created it

Notes:
- A mark is kept per Connector and tool with a fingerprint (SHA-256 of name, description and input schema). Only the person who connected sets it (`POST /api/connectors/<id>/allow`; the Host owner may not); `can_allow` and `allowed` come with the list.
- The mark goes when the tool changes: on every refresh of the tool list, and at the call itself, where the Host lists the server's tools in the same session first. A marked tool whose live fingerprint differs from the mark is not called ("has changed ... the person will be asked"). A Task also needs the fingerprint it loaded to match the mark to skip asking, so a tool re-marked after a Task loaded it still asks in that Task.
- Every call (made, refused or failed) is stored with its Task, the Task creator, time, whether it ran unasked, and the outcome; `GET /api/connectors/<id>/calls` shows the newest 200 to the person who connected and the Host owner. Calls to a removed Connector are not listed (its marks go too; the call rows stay in the file).
- UI: a "allow without asking" checkbox per tool for the person who connected, and "Show calls". Not checked in a browser.
