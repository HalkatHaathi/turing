# Embeddings are computed on the Host and stored in Qdrant

Context items are embedded by one small open model running on the Host, and their vectors are kept in Qdrant, a separate Docker container that only our service can reach. One model for everybody is needed because vectors from different models cannot be compared, a person's Provider may have no embeddings API, and indexing should not cost money or send documents out. Repository code is not indexed: it would add embedding and storage cost and go stale with every edit, and the agent already searches it in the Sandbox.

## Considered Options

SQLite full-text search alone needs no new service but misses passages that use different words. Vectors inside SQLite would also avoid a service, but we want a vector database that can move to its own machine by changing an address.

## Consequences

The uploaded files on the Host are the source of truth and the index can be rebuilt from them. Changing the embedding model means re-indexing everything.
