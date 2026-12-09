# 10: Context folders and storage caps

**What to build:** A person uploads folders as static copies, within caps the Host owner controls.

**Blocked by:** 09

**Status:** done

**Spec:** `../spec.md`, stories 3-5, 12, 16-18

- [x] Several folders per repository; uploading the same name again replaces the whole copy
- [x] Unsupported types, `.git`, dependency and build folders, `.env` and key files are skipped and listed with reasons
- [x] Defaults: 500 files and 50 MB per folder; 200 MB and 1,000 items per repository; 50 MB per Task; 5 GB for the Host; all changeable
- [x] An upload over a cap is refused whole with the reason; use of each cap is shown
- [x] One upload is indexed at a time by default, in batches
- [x] Folder names and item counts are listed to the agent at Task start
- [x] A folder upload is tried from a real browser

Notes:
- A folder is a group of items sharing a `folder` name (and a `path` inside it); each file is one item, titled `folder/path`. Uploading a name again makes the folder hold exactly the new files: new paths added, same paths replaced through the versioned replace (unchanged ones not embedded again), missing paths removed. Only its uploader or the Host owner may replace or delete a folder; refused while any of its files is still being indexed.
- Skipped with reasons (server decides; the browser sends the rules from `/api/context/usage`): Git, dependency and build folders (`SKIP_DIRS`), secret names and private-key content, lock files, unsupported types, empty, over the file cap, not readable. The browser counts files inside skipped folders without sending them. PDF and DOCX are "unsupported" until ticket 11.
- Caps live in the Host's context database (`settings`), changed by the Host owner only, on the Context page or `POST /api/context/caps`. They apply to typed text, single files, Task items and folders alike. An upload over a cap is refused whole, saying which. A folder replacement counts only what it adds beyond the copy it replaces.
- Folder names and counts reach the agent at Task start (the `context` event and the instructions).
- Shortcut: one upload is indexed at a time, always (a lock); the "by default" setting for more is not added.
- Shortcut: the file cap is also changeable; a folder is sent as one JSON request (up to 60 MB) with text read in the browser.
- Tried in the browser pane with synthetic File objects carrying `webkitRelativePath` (the pane cannot open the system folder picker): upload, skipped list, re-upload replacing, cap refusal. Not tried: the real OS folder picker, the Change caps form.
