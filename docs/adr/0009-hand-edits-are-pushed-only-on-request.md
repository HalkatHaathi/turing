# Hand edits after a Task finishes are pushed only on request

A **Hand edit** made after a **Task** came to rest reaches its pull request only when the creator presses "Push my changes", after seeing what will be pushed. The tests are not run on it, and the commit's message says so. Pushing automatically was rejected because code that ran in the **Sandbox** can also change files, and nobody would have looked at them.
