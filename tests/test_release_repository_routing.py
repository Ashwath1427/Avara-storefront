"""Per-platform GitHub release routing tests; all network calls are mocked."""
import json
import os
import unittest
from email.message import Message
from urllib.error import HTTPError
from unittest.mock import patch

from storefront import server


class _Response:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, *_args):
        return json.dumps(self.payload).encode()

    def close(self):
        return None


class _GitHub:
    def __init__(self):
        self.calls = []

    def open(self, request, timeout=0):
        url = request.full_url
        self.calls.append(url)
        if "/releases/tags/" in url:
            tag = url.rsplit("/", 1)[-1]
            if tag == "v1.3.3":
                return _Response({"assets": [{"id": 733, "name": "customer.exe", "size": 100, "digest": "sha256:" + "a" * 64}]})
            if tag == "v1.2.8":
                return _Response({"assets": [{"id": 728, "name": "mac.dmg", "size": 200, "digest": "sha256:" + "b" * 64}]})
        if "/releases/assets/" in url:
            asset_id = url.rsplit("/", 1)[-1]
            headers = Message()
            headers["Location"] = f"https://assets.example/{asset_id}"
            raise HTTPError(url, 302, "Found", headers, None)
        raise AssertionError(f"Unexpected GitHub URL path: {url}")


class ReleaseRepositoryRoutingTests(unittest.TestCase):
    def test_windows_override_and_mac_default_route_lookup_and_signed_asset_redirect(self):
        github = _GitHub()
        old_assets = server._asset_cache.copy()
        old_repos = server._asset_repo_by_id.copy()
        server._asset_cache.clear()
        server._asset_repo_by_id.clear()
        try:
            with patch.dict(os.environ, {
                "AVARA_RELEASES_REPO": "Ashwath1427/avara-releases",
                "AVARA_RELEASES_TOKEN": "test-token",
            }, clear=False), patch.object(server, "_github_opener", github):
                windows = {"size": 100, "sha256": "a" * 64, "github": {
                    "repo": "Ashwath1427/Avara-storefront", "tag": "v1.3.3", "asset": "customer.exe"}}
                mac = {"size": 200, "sha256": "b" * 64, "github": {"tag": "v1.2.8", "asset": "mac.dmg"}}

                windows_id = server.github_asset_id(windows)
                mac_id = server.github_asset_id(mac)

                self.assertEqual(windows_id, 733)
                self.assertEqual(mac_id, 728)
                self.assertEqual(server.github_download_link(windows_id),
                                 ("redirect", "https://assets.example/733"))
                self.assertEqual(server.github_download_link(mac_id),
                                 ("redirect", "https://assets.example/728"))
                self.assertIn(
                    "https://api.github.com/repos/Ashwath1427/Avara-storefront/releases/tags/v1.3.3",
                    github.calls,
                )
                self.assertIn(
                    "https://api.github.com/repos/Ashwath1427/avara-releases/releases/tags/v1.2.8",
                    github.calls,
                )
                self.assertIn(
                    "https://api.github.com/repos/Ashwath1427/Avara-storefront/releases/assets/733",
                    github.calls,
                )
                self.assertIn(
                    "https://api.github.com/repos/Ashwath1427/avara-releases/releases/assets/728",
                    github.calls,
                )

                # Cache hits must restore the asset-to-repository mapping used by redirects.
                server._asset_repo_by_id.clear()
                self.assertEqual(server.github_asset_id(windows), 733)
                self.assertEqual(server._asset_repo_by_id[733], "Ashwath1427/Avara-storefront")
        finally:
            server._asset_cache.clear()
            server._asset_cache.update(old_assets)
            server._asset_repo_by_id.clear()
            server._asset_repo_by_id.update(old_repos)

    def test_cached_storage_readiness_remains_independent_of_github_repos(self):
        key = "synthetic-sha"
        old = server._parts_ready_cache.copy()
        try:
            server._parts_ready_cache[key] = (__import__("time").monotonic() + 60, True)
            self.assertTrue(server.storage_parts_ready({"sha256": key, "parts": []}))
        finally:
            server._parts_ready_cache.clear()
            server._parts_ready_cache.update(old)

    def test_manifest_serves_installers_from_private_releases_repo_only(self):
        with open(server.ROOT / "universal-installers.json", encoding="utf-8") as manifest_file:
            platforms = json.load(manifest_file)["platforms"]
        self.assertNotIn("repo", platforms["windows"]["github"])
        self.assertNotIn("repo", platforms["mac-arm64"]["github"])


if __name__ == "__main__":
    unittest.main()
