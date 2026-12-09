# 08: File items, replace and delete

**What to build:** A person uploads text, Markdown and code files, sees the repository's items, and replaces or deletes them.

**Blocked by:** 07

**Status:** done

**Spec:** `../spec.md`, stories 2, 6, 13, 14, 15, 24

- [x] Items list shows who added each one
- [x] Only the uploader or the Host owner (a new Host setting) can replace or delete
- [x] Replacement is all or nothing; searches see only current versions; old files and vectors are removed
- [x] Unchanged content is not embedded again
- [x] A running Task is told that passages from a replaced or deleted item are outdated
- [x] `.env` and key files are refused; the screen warns that secrets inside ordinary files are not detected
- [x] 10 MB per file; uploaded names are never used as Host paths
- [x] The index can be rebuilt from the files on the Host
- [x] Web routes check identity

Notes:
- Uploads: the browser reads a text, Markdown or code file and sends it as text with its name; the name is only a label (its folders are cut off) and is never a path on the Host. Refused: names `.env*`, `*.pem`, `*.key`, `*.p12`, `*.pfx`, `*.keystore`, `id_rsa`/`id_dsa`/`id_ecdsa`/`id_ed25519`, `.npmrc`, `.netrc`; any text holding a `BEGIN ... PRIVATE KEY` line; text with NUL bytes; more than 10 MB. The page says that secrets inside ordinary files are not detected. PDF and DOCX come with ticket 11.
- The Host owner is named with `--host-owner PERSON` (the identity Tailscale gives them). Without it only uploaders may change their items.
- An item has a live version and a pending one; the pending replaces the live only when wholly indexed. A failed replacement keeps the old version in use and says so beside the item. Searches ignore passages of any version but the live one, so they never mix. Old vectors are removed after the switch (best effort: if Qdrant fails to delete, searches still ignore them and a rebuild clears them).
- Same content and title: nothing is embedded again. A new title alone is embedded again, since titles are stored with the passages.
- A replacement of an item that is still being indexed is refused with a message to try again.
- Working Tasks of the repository (queued, running or paused) get a `context_outdated` event; the instructions of every later request name the changed items as outdated until the next follow-up.
- Rebuild: `--rebuild-context` empties Qdrant and indexes every item again from the files on the Host.
- The text of each version is a file on the Host, `<db>.context-files/<item number>/<sha256>.txt`: only numbers and a hash make up a path, never an uploaded name. Files no version needs are removed; an item that was added but never written is dropped at start; databases that held the text are migrated to files.
- Accepted: a new title alone re-embeds the item (policies can change like that). Deviation to know: the Task notice goes to every working Task of the repository, whether or not it used the item; databases from ticket 06 are migrated and their items indexed again.
- Real Qdrant tests cover removal of old versions and reset. The page was used in a browser: typed item indexed with the real model, Replace and Delete shown. File picking and Delete were not clicked.
