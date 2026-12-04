# The agent loop runs on the host, not in the sandbox

The loop runs on the host and sends only file edits and commands into the sandbox. Running it inside the sandbox was the first choice, but that puts model API keys next to untrusted repository code. This also keeps task history when a sandbox dies, at the cost that the host must stay on while a task runs.
