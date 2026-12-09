import tempfile
import unittest
from pathlib import Path

from cloud_agent.providers import ProviderStore


class BaseUrlTest(unittest.TestCase):
    def test_a_base_url_with_a_stray_quote_is_refused(self):
        store = ProviderStore(Path(tempfile.mkdtemp()) / "x.db", make=lambda *a: None)
        with self.assertRaises(ValueError):
            store.add("me", "c", "anthropic", "m", "k", 'https://gw.example.com/abc"')
        store.add("me", "c", "anthropic", "m", "k", "https://gw.example.com/abc")


if __name__ == "__main__":
    unittest.main()
