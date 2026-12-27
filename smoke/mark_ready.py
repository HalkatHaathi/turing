"""Against real GitHub: open a draft pull request on a throwaway repository, then mark it ready.

GITHUB_TOKEN=... .venv/bin/python -m smoke.mark_ready owner/name
It leaves one branch and one open pull request behind for you to check and close.
"""
import os
import sys
import time

from cloud_agent.github import GitHub

repo = sys.argv[1]
github = GitHub({"me": os.environ["GITHUB_TOKEN"]}).as_("me")
name = f"smoke-ready-{int(time.time())}"
patch = f"diff --git a/{name}.txt b/{name}.txt\nnew file mode 100644\n--- /dev/null\n+++ b/{name}.txt\n@@ -0,0 +1 @@\n+smoke\n"
url = github.open_pull_request(repo, name, github.head(repo), "Smoke: mark ready", "Close me.", patch, draft=True)
print("draft:", url)
print("merge (expect current):", github.merge_default(repo, name))
print("ready:", github.mark_ready(repo, name))
