"""Real Qdrant in Docker, and the real embedding model. Skipped unless Docker and the Qdrant image are ready."""
import secrets
import subprocess
import time
import unittest

from cloud_agent import qdrant
from cloud_agent.context import Context, LocalEmbedder
from cloud_agent.docker_sandbox import DockerSandbox
from cloud_agent.docker_sandbox import IMAGE as SANDBOX_IMAGE
from cloud_agent.fakes import HashEmbedder

from . import test_docker_sandbox
from . import test_task_service as base

NAME, PORT = "cloud-agent-qdrant-test", 6398


def image_ready():
    try:
        return subprocess.run(["docker", "image", "inspect", qdrant.IMAGE], capture_output=True, timeout=20).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def have_model():
    try:
        import fastembed  # noqa: F401
    except ImportError:
        return False
    return True


@unittest.skipUnless(image_ready(), f"needs a running Docker with {qdrant.IMAGE}")
class QdrantTest(unittest.TestCase):
    setUp = base.TaskServiceTest.setUp

    @classmethod
    def setUpClass(cls):
        cls.key = secrets.token_urlsafe(16)
        qdrant.start(cls.key, PORT, NAME)
        # cleanups run last first: the volume cannot go while the container uses it
        cls.addClassCleanup(lambda: subprocess.run(["docker", "volume", "rm", NAME], capture_output=True))
        cls.addClassCleanup(lambda: subprocess.run(["docker", "rm", "-f", "-v", NAME], capture_output=True))
        cls.url = f"http://127.0.0.1:{PORT}"
        deadline = time.monotonic() + 60
        while True:
            try:
                qdrant.Qdrant(cls.url, cls.key)._call("GET", "/collections")
                return
            except RuntimeError:
                assert time.monotonic() < deadline, "Qdrant did not start"
                time.sleep(1)

    def store(self, embedder):
        index = qdrant.Qdrant(self.url, self.key, collection="t" + secrets.token_hex(4))
        return Context(self.tmp / "events.db", embedder, index), index

    def test_a_passage_is_found_by_its_exact_words_and_only_in_its_repository(self):
        store, index = self.store(HashEmbedder())
        store.add("me/app", "Errors", "Error E-4471 means the payment gateway timed out.\n\nUnrelated text about lunch.", "a")
        store.add("me/lib", "Other", "Error E-4471 in the other repository.", "a")
        store.wait()
        self.assertEqual([i["state"] for i in store.items("me/app")], ["ready"])
        found = store.search("E-4471", ["me/app"], 5)
        self.assertEqual({p["repo"] for p in found}, {"me/app"})
        self.assertIn("payment gateway", found[0]["text"])
        index.forget(found[0]["item"])
        self.assertEqual(store.search("E-4471", ["me/app"], 5), [])

    def test_a_replaced_item_leaves_only_its_new_passages_and_the_index_can_be_rebuilt(self):
        store, index = self.store(HashEmbedder())
        item = store.add("me/app", "Notes", "The old rule: rotate the password every Monday.", "a")
        store.wait()
        store.replace(item, "", "The new rule: rotate the password every Friday.", "a")
        store.wait()
        versions = index._call("POST", f"/collections/{index.collection}/points/scroll",
                               {"limit": 10, "with_payload": True})["points"]
        self.assertEqual({p["payload"]["version"] for p in versions}, {2})  # the old vectors were removed in Qdrant
        self.assertIn("Friday", store.search("rotate password", ["me/app"], 3)[0]["text"])
        index.reset()
        self.assertEqual(index.search([0.0] * 128, {"indices": [1], "values": [1.0]}, ["me/app"], 3), [])
        store.rebuild()
        store.wait()
        self.assertIn("Friday", store.search("rotate password", ["me/app"], 3)[0]["text"])

    def test_a_wrong_key_is_refused(self):
        with self.assertRaisesRegex(RuntimeError, "refused .401"):
            qdrant.Qdrant(self.url, "wrong")._call("GET", "/collections")

    @unittest.skipUnless(test_docker_sandbox.image_ready(), f"needs the Sandbox image {SANDBOX_IMAGE}")
    def test_a_sandbox_cannot_reach_it(self):
        probe = ("import urllib.request as u\n"
                 f"for host in ('host.docker.internal', '172.17.0.1'):\n"
                 "    try:\n"
                 f"        u.urlopen(f'http://{{host}}:{PORT}/collections', timeout=5); print(host, 'reached')\n"
                 "    except Exception as e:\n"
                 "        print(host, 'blocked' if not hasattr(e, 'code') else f'answered {e.code}')\n")
        with DockerSandbox() as sandbox:
            sandbox.write_file("/tmp/probe.py", probe)
            _, output = sandbox.run("python3 /tmp/probe.py")
        self.assertEqual(output.count("blocked"), 2, output)  # the probe itself ran
        self.assertNotIn("reached", output)
        self.assertNotIn("answered", output)  # not even the 401 that a wrong key gets: nothing came back

    @unittest.skipUnless(have_model(), "needs fastembed")
    def test_the_real_model_finds_a_passage_that_uses_other_words(self):
        store, _ = self.store(LocalEmbedder())
        store.add("me/app", "Staging", "The staging database password rotates every Monday. Fetch the new one from the vault.", "a")
        store.add("me/app", "Office", "Lunch on Fridays is pizza from the place next door. Order before eleven.", "a")
        store.wait()
        self.assertEqual([i["state"] for i in store.items("me/app")], ["ready", "ready"], store.items("me/app"))
        self.assertEqual(store.search("when do we change the db credentials?", ["me/app"], 2)[0]["title"], "Staging")
        self.assertEqual(store.search("what food is there on Friday", ["me/app"], 2)[0]["title"], "Office")


if __name__ == "__main__":
    unittest.main()
