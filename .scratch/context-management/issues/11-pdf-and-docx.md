# 11: PDF and DOCX items

**What to build:** PDF and DOCX files can be uploaded alone or inside a folder.

**Blocked by:** 08

**Status:** done

**Spec:** `../spec.md`, stories 2

- [x] Their text is searchable and readable
- [x] Extraction limits size and time; a file that exceeds them or has no text shows as failed with a reason

Notes:
- Library: `pypdf==6.21.4` (pure Python; added to requirements.txt with the user's OK). DOCX is read with the standard library (`word/document.xml`: paragraphs, tabs, breaks; tables read as their paragraphs; headers, footnotes and text boxes are not read).
- The original is kept on the Host as `<hash>.pdf` or `<hash>.docx`; the extracted text is written beside it as `<hash>.txt` when the item is indexed, and is what is searched and read. Extraction happens in the background indexing step, so a bad file shows as `failed` with the reason, and a bad replacement leaves the earlier version in use.
- Limits: reading runs in a separate `python -I` process (`cloud_agent/extract.py`) with a 60 s time limit; 2,000 pages; 100 MB of unzipped XML; 20 M characters out; extracted text may not exceed the file cap; encrypted PDFs, files with no text (scans) and files whose bytes are not of their kind (`%PDF-`, `PK`) are refused or failed with a reason. Private keys inside the text fail the item.
- Upload: the web sends `data` (base64) instead of `text`, for single items, Task items, folder entries and the composer; sizes and caps count the original's bytes.
- Not done: OCR for scans; a memory cap on the extraction process (only time and output limits).
- Not tried in a browser: another, uncommitted change to the web shell (a Memory pane) took the Context page out of the navigation while this was built, so only tests cover the upload; the TypeScript compiles.
