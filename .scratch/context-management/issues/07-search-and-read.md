# 07: The agent searches and reads Context items

**What to build:** The agent finds what the starting passages missed, by meaning or by exact name.

**Blocked by:** 06

**Status:** done except the check on a team's own documents

**Spec:** `../spec.md`, stories 20-22

- [x] `search_context` combines meaning and keyword matches by rank
- [x] `read_context` returns an item or part of it, within the Task's scope only
- [x] Both are available to question-only Tasks
- [x] The instructions state the order of trust between messages, code, Findings, Context items and Connector results
- [x] The stream shows what was read
- [ ] Retrieval quality is tried on real team documents with the real model (tried on this project's own documents, see the notes; a team's own are still to try)

Notes:
- `search_context(query)` returns the 5 best passages, each headed `[item N: title]`; `read_context(item, start)` returns an item in parts of up to 19,800 characters with `[more follows]`, only for the repositories of the Task (another repository's item answers "there is no Context item N"). Both are always listed, are in the question-only subset, and their results are never saved to the Host at compaction: the placeholder says to call the tool again. If Qdrant is down the tool answers with the error and the Task goes on.
- Meaning and keywords are combined by Qdrant's reciprocal rank fusion (dense vectors and IDF-weighted sparse word counts).
- The order of trust and the quoted-data rule are in the instructions of both kinds of Task.
- Retrieval quality, tried with the real model and real Qdrant on this project's own documents (README, SPEC, GLOSSARY and the ADRs, 14 items) rather than on a team's: 14 questions, 10 worded differently from the text and 4 exact names. The passage holding the answer was in the top 5 for 14 of 14, in the top 3 for 12 of 14 and first for 6 of 14. Exact names were first 3 of 4 times. Searches took 7-26 ms, indexing the 14 documents 4 s. Because first place is often missed, the starting passages and the 5 results are better read as a short list than as an answer. Not yet tried on a team's own documents.
