"""What the deploy files rely on: the Host's own public address is blocked for Sandboxes."""
import os
import unittest
from unittest import mock

from cloud_agent import docker_sandbox


class HostAddressTest(unittest.TestCase):
    def setUp(self):
        docker_sandbox.host_addresses.cache_clear()
        self.addCleanup(docker_sandbox.host_addresses.cache_clear)

    def test_the_named_public_addresses_are_blocked(self):
        with mock.patch.dict(os.environ, {"HOST_PUBLIC_IP": "203.0.113.7, 198.51.100.2"}):
            self.assertEqual(docker_sandbox.host_addresses(), ["203.0.113.7/32", "198.51.100.2/32"])

    def test_a_mistyped_address_stops_the_start(self):
        with mock.patch.dict(os.environ, {"HOST_PUBLIC_IP": "203.0.113"}):
            with self.assertRaises(ValueError):
                docker_sandbox.host_addresses()

    def test_a_machine_with_no_metadata_blocks_nothing_extra(self):
        with mock.patch.dict(os.environ, {"HOST_PUBLIC_IP": ""}), \
                mock.patch("urllib.request.urlopen", side_effect=OSError):
            self.assertEqual(docker_sandbox.host_addresses(), [])


if __name__ == "__main__":
    unittest.main()
