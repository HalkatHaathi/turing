# 06: A typed Context item reaches the agent

**What to build:** A person types a Context item for a repository, and the next Task on it starts with the matching passages.

**Blocked by:** None (can start immediately)

**Status:** done

**Spec:** `../spec.md`, stories 1, 7, 11, 19, 22, 25

- [x] Add text for a repository in the web app; its state shows waiting, indexing, ready or failed with a reason
- [x] Qdrant runs in Docker on the Host's loopback with a key; a test shows a Sandbox cannot reach it
- [x] A local Embedder indexes passages in the background; a deterministic fake is used in tests
- [x] At Task start and on follow-up, matching passages with their sources take at most 5% of the window and 8,000 tokens
- [x] The passages are recorded in the Event log, shown in the stream, and not searched again on resume
- [x] Items of another repository never appear
- [x] If search is unavailable the Task runs and says why
- [x] Memory and indexing speed beside three Sandboxes are measured and noted in this ticket

Notes:
- Built: `cloud_agent/context.py` (items in `<db>.context`, passages of about 1,600 characters, sparse word vectors, indexing in the background one item at a time, `LocalEmbedder` using fastembed with `BAAI/bge-small-en-v1.5`, kept in `~/.cache/cloud-agent/embeddings`), `cloud_agent/qdrant.py` (REST client over urllib and `start()` for the Docker container, loopback only, with a key), fakes `HashEmbedder` and `MemoryIndex`, the `context` event, a Context page and a stream note in the web app. `--start-qdrant` runs the container (image `qdrant/qdrant:v1.15.0`, 304 MB on disk); nothing is pulled unless that flag is given. `fastembed==0.9.1` is in `requirements.txt`.
- The embedding library is imported only when it is first used, so a Host without it still runs: the item fails with the reason beside it and Tasks note that search is unavailable.
- Real tests (`tests/test_qdrant.py`, skipped without Docker and the image): exact words and meaning with real Qdrant, repository filter, wrong key refused, a Sandbox gets nothing back from Qdrant's port, and the real model finds "change the db credentials" for a passage about the password rotating.
- Sandbox reach: a plain container on Docker Desktop for Mac CAN reach the Host's loopback ports through `host.docker.internal` (it got 401 without the key). The Sandbox's own firewall blocks private ranges, so a real Sandbox gets no answer at all; the test relies on that firewall and on the key never being given to a Sandbox. Do not remove either.
- Measured on an 8 GB Mac (Docker VM 7.7 GB): the embedding model takes 660 MB of the Host process once loaded and embeds about 16 passages a second (a 100,000-character item, about 70 passages, in 5 seconds); first use downloads the model (about 130 MB, 20 s). Qdrant takes 24 MB empty and 192 MB with 5,000 passages (about 8 MB of text), and a search takes about 30 ms. Three Sandboxes may each use 2 GB (their limit), so 6 GB + 0.2 GB for Qdrant fits in the Docker VM, and the Host process adds 0.7 GB beside it: tight on an 8 GB computer, mainly because of the Sandbox limit.
- Known limits: no cut-off for how poor a match may be (with few items, unrelated passages follow the good ones; needs real documents, ticket 07). A passage that would overflow the room is cut to fit, and below 200 characters of room none is added. The Context page compiled but has not been looked at in a browser.
