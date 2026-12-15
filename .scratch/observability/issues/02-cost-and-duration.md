# 02: Cost, tokens and durations per Task

**What to build:** Token, cache, step, duration and tool-error figures per Task, and an estimated money cost from a dated public price list.

**Blocked by:** 01

**Status:** done

**Spec:** `../spec.md`

- [x] Price list fetched when a Provider is added and refreshed weekly
- [x] A person can override a price; unknown models show tokens only
- [x] Figures are labelled estimated, with the price date

Notes:
- `cloud_agent/prices.py`: dollars per million tokens, from LiteLLM's public price list (`LIST_URL`), looked up in the background when a Provider is added or when a price is asked for and is over a week old; kept with its date. A failed fetch is retried after an hour. A person's own price (`POST /api/prices`, cleared with `/api/prices/clear`) stands in for the list's for that person only; `GET /api/prices` lists the prices of their Providers' models. No Settings screen for it yet.
- `TaskService.figures(task_id)`: tokens, cache hit, steps, seconds, tool calls and errors (an output starting "error" counts), approvals asked and rejected, model and an estimated cost (`estimated: true`, with the price date and whether it is the list's or the person's). Cost is None where no price is known. Endpoint and view come with ticket 05.
- Tokens are counted by model in the Insights (`model` / `input`, `output`, `cached`, in `amount`), with no Teammate; the store gained an `amount` column for this.
- A model name the list does not carry (a custom router name) has no price until the person sets one.
