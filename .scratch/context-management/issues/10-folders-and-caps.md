# 10: Context folders and storage caps

**What to build:** A person uploads folders as static copies, within caps the Host owner controls.

**Blocked by:** 09

**Status:** ready-for-agent

**Spec:** `../spec.md`, stories 3-5, 12, 16-18

- [ ] Several folders per repository; uploading the same name again replaces the whole copy
- [ ] Unsupported types, `.git`, dependency and build folders, `.env` and key files are skipped and listed with reasons
- [ ] Defaults: 500 files and 50 MB per folder; 200 MB and 1,000 items per repository; 50 MB per Task; 5 GB for the Host; all changeable
- [ ] An upload over a cap is refused whole with the reason; use of each cap is shown
- [ ] One upload is indexed at a time by default, in batches
- [ ] Folder names and item counts are listed to the agent at Task start
- [ ] A folder upload is tried from a real browser
