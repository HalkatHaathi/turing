# Recover tasks from our own event log, run by DBOS

Every event of a task is appended to a log on the host, and code changes are saved after each step, so a new agent loop or a new sandbox can continue where the last one stopped (modelled on Anthropic's published Managed Agents design). DBOS, an MIT-licensed Python library, restarts interrupted tasks and handles the queue and time limits without a separate service.

## Considered Options

Inngest needs a separate server that is source-available (SSPL). Trigger.dev needs a much heavier self-hosted stack and is not Python-first.

DBOS keeps its own state in a SQLite file beside the Event log. It only re-runs an interrupted Task: what has been done, and how often the Task has been resumed, is read from the Event log.
