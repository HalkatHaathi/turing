"""Qdrant, the vector database for Context items: a Docker container that only this computer can reach."""
import json
import subprocess
import urllib.error
import urllib.request

from . import insights

# pinned: a new release may change the API
IMAGE = "qdrant/qdrant:v1.15.0"
NAME = "cloud-agent-qdrant"


def start(key, port=6333, name=NAME, storage=None):
    """Run the container if it is not running: published on this computer's loopback, answering only with the key."""
    if subprocess.run(["docker", "ps", "-q", "-f", f"name=^{name}$"], capture_output=True, text=True).stdout.strip():
        return
    subprocess.run(["docker", "rm", "-f", name], capture_output=True)  # a stopped one may hold an older key
    subprocess.run(["docker", "run", "-d", "--name", name, "--restart", "unless-stopped",
                    "-p", f"127.0.0.1:{port}:6333", "-e", f"QDRANT__SERVICE__API_KEY={key}",
                    "-v", f"{storage or name}:/qdrant/storage", IMAGE], check=True, capture_output=True)


class Qdrant:
    """Dense and sparse vectors in one collection, filtered by repository."""

    def __init__(self, url, key, collection="context"):
        self.url, self.key, self.collection, self._made = url.rstrip("/"), key, collection, False

    def _call(self, method, path, body=None):
        with insights.timed("qdrant", method.lower()):
            return self._request(method, path, body)

    def _request(self, method, path, body=None):
        request = urllib.request.Request(
            f"{self.url}{path}", method=method, data=None if body is None else json.dumps(body).encode(),
            headers={"api-key": self.key, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return json.load(response)["result"]
        except urllib.error.HTTPError as error:
            raise RuntimeError(f"Qdrant refused ({error.code}): {error.read()[:200].decode('utf-8', 'replace')}") from None
        except OSError:
            raise RuntimeError(f"Qdrant is not reachable at {self.url}") from None

    def _ready(self, size):
        if not self._made and not self._call("GET", f"/collections/{self.collection}/exists")["exists"]:
            self._call("PUT", f"/collections/{self.collection}", {
                "vectors": {"dense": {"size": size, "distance": "Cosine"}},
                "sparse_vectors": {"sparse": {"modifier": "idf"}}})
        self._made = True

    def upsert(self, points):
        self._ready(len(points[0]["dense"]))
        self._call("PUT", f"/collections/{self.collection}/points?wait=true", {"points": [
            {"id": p["id"], "vector": {"dense": p["dense"], "sparse": p["sparse"]}, "payload": p["payload"]}
            for p in points]})

    def forget(self, item, below=None):
        """Drop the item's points: all of them, or those of versions below `below`."""
        must = [{"key": "item", "match": {"value": item}}]
        if below is not None:
            must.append({"key": "version", "range": {"lt": below}})
        self._call("POST", f"/collections/{self.collection}/points/delete?wait=true", {"filter": {"must": must}})

    def reset(self):
        self._call("DELETE", f"/collections/{self.collection}")
        self._made = False

    def search(self, dense, sparse, repos, limit):
        self._ready(len(dense))
        where = {"must": [{"key": "repo", "match": {"any": repos}}]}
        found = self._call("POST", f"/collections/{self.collection}/points/query", {
            "prefetch": [{"query": dense, "using": "dense", "limit": 2 * limit, "filter": where},
                         {"query": sparse, "using": "sparse", "limit": 2 * limit, "filter": where}],
            "query": {"fusion": "rrf"}, "limit": limit, "with_payload": True, "filter": where})
        return [point["payload"] for point in found["points"]]
