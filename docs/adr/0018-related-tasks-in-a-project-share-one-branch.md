# Related Tasks in a Project share one branch

In a **Project**, Tasks that are related or depend on one another commit to one branch and end in one pull request; unrelated groups get their own branches. A dependent Task starts once the Task it needs has committed its result, without waiting for a merge, because work is often reviewed and merged only when the whole piece is done. If a needed Task fails and a retry is not approved, it and every Task that depends on it are dropped.

## Considered Options

One pull request per Task keeps reviews small, but a dependent Task would have to wait for a merge (ADR 0007: a new Task starts from the default branch) or stack branches. One branch for the whole Project gives a single final pull request, but unrelated work could then not be merged or rejected on its own.

## Consequences

One group's pull request is reviewed and merged as a whole; leaving out one Task's work means reverting its commits.
