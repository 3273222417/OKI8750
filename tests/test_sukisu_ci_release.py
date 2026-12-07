"""Release migration and source/Manager consistency tests without network."""

import copy
from io import BytesIO
import json
from pathlib import Path
import sys
import struct
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from resolve_sukisu_ci import ReleaseError, fetch_json, identity, release_api, resolve, select_asset
from verify_manager_apk import verify


ANCHOR = "https://git.zako.shirkneko.top:20004/api/v1/repos/shirkneko/SukiSU/releases/tags/manager-ci"
PAGE = "https://codeberg.org/zako_nya/SukiSU/releases/tag/manager-ci"
API = "https://codeberg.org/api/v1/repos/zako_nya/SukiSU/releases/tags/manager-ci"
CNB = "https://cnb.cool/sukisu-nova/Release/-/tree/manager-ci"
SHA = "fa770b1f0f3069a19a5e46a4389e6b32a11efb46"


def metadata(version=35138, target=SHA):
    return {"tag_name": "manager-ci", "name": f"Manager CI ({version})", "target_commitish": target,
            "html_url": "https://git.zako.shirkneko.top:20004/shirkneko/SukiSU/releases/tag/manager-ci",
            "body": "Rolling Manager CI build.\n下载 / Download: " + PAGE, "assets": []}


def published(version=35138, target=SHA):
    name = f"SukiSU_Nova_v3.0.0-r1_{version}-arm64-v8a-release.apk"
    return {"tag_name": "manager-ci", "name": f"Manager CI ({version})", "target_commitish": "main",
            "body": f"# Manager CI ({version})\n\n- Commit: `{target}`\n- Branch: `main`\n",
            "assets": [{"name": name, "browser_download_url": PAGE.replace("/tag/", "/download/") + "/" + name,
                        "size": 13348411}]}


class ReleaseTests(unittest.TestCase):
    def resolver(self, anchor, release):
        responses = {ANCHOR: anchor, API: release}
        calls = []

        def fetch(url):
            calls.append(url)
            result = responses[url]
            if isinstance(result, Exception):
                raise result
            return copy.deepcopy(result)

        return resolve(ANCHOR, PAGE, fetch=fetch), calls

    def test_current_codeberg_release_with_main_target(self):
        result, calls = self.resolver(metadata(), published())
        self.assertEqual((35138, SHA), (result["version"], result["target"]))
        self.assertEqual(API, result["metadata_url"])
        self.assertEqual([ANCHOR, API], calls)

    def test_future_ci_updates_without_any_version_pin(self):
        result, _ = self.resolver(metadata(35139, "a" * 40), published(35139, "a" * 40))
        self.assertEqual(35139, result["version"])
        self.assertIn("35139-arm64", result["asset"]["name"])

    def test_official_link_can_move_to_another_supported_forge(self):
        anchor, release = metadata(), published()
        page = "https://github.com/SukiSU-Nova/SukiSU-Nova/releases/tag/manager-ci"
        api = "https://api.github.com/repos/SukiSU-Nova/SukiSU-Nova/releases/tags/manager-ci"
        anchor["body"] = "Download: " + page
        release["assets"][0]["browser_download_url"] = page.replace("/tag/", "/download/") + "/" + release["assets"][0]["name"]
        responses = {ANCHOR: anchor, api: release}
        result = resolve(ANCHOR, PAGE, fetch=responses.__getitem__)
        self.assertEqual(page, result["release_url"])
        self.assertEqual(api, result["metadata_url"])

    def test_manifest_layout_is_a_supported_migration_destination(self):
        anchor, release = metadata(), published()
        anchor["body"] = "Download: " + CNB
        release.pop("target_commitish")
        release["assets"][0]["browser_download_url"] = "https://cnb.cool/sukisu-nova/Release/-/git/raw/manager-ci/apks/" + release["assets"][0]["name"]
        responses = {ANCHOR: anchor, release_api(CNB, "manager-ci"): release}
        result = resolve(ANCHOR, PAGE, fetch=responses.__getitem__)
        self.assertEqual(SHA, result["target"])
        self.assertEqual(CNB, result["release_url"])

    def test_frozen_cnb_does_not_disable_independent_release_fallback(self):
        anchor = metadata()
        anchor["body"] = "Download: " + CNB
        responses = {ANCHOR: anchor, release_api(CNB, "manager-ci"): ReleaseError("HTTP 403: Repo frozen"), API: published()}
        calls = []

        def fetch(url):
            calls.append(url)
            value = responses[url]
            if isinstance(value, Exception):
                raise value
            return value

        result = resolve(ANCHOR, PAGE, fetch=fetch)
        self.assertEqual(SHA, result["target"])
        self.assertEqual(1, calls.count(release_api(CNB, "manager-ci")))
        self.assertEqual(1, calls.count(API))

    def test_anchor_outage_uses_current_official_release(self):
        result, _ = self.resolver(ReleaseError("network timeout", True), published())
        self.assertEqual(35138, result["version"])

    def test_mirror_version_mismatch_is_not_accepted(self):
        with self.assertRaisesRegex(ReleaseError, "differs from official") as error:
            self.resolver(metadata(), published(35137))
        self.assertTrue(error.exception.transient)

    def test_mirror_commit_mismatch_is_not_accepted(self):
        with self.assertRaisesRegex(ReleaseError, "differs from official"):
            self.resolver(metadata(), published(target="a" * 40))

    def test_title_and_filename_version_mismatch(self):
        release = published()
        release["assets"][0]["name"] = release["assets"][0]["name"].replace("35138", "35137")
        with self.assertRaisesRegex(ReleaseError, "no matching"):
            select_asset(release, PAGE, 35138, "manager-ci")

    def test_body_and_exact_release_target_must_agree(self):
        release = published()
        release["target_commitish"] = "a" * 40
        with self.assertRaisesRegex(ReleaseError, "disagree"):
            identity(release, "manager-ci")

    def test_mutable_branch_without_body_commit_rejected(self):
        release = published()
        release["body"] = "Download current Manager"
        with self.assertRaisesRegex(ReleaseError, "exact commit"):
            identity(release, "manager-ci")

    def test_unrelated_links_do_not_become_fetch_destinations(self):
        anchor = metadata()
        anchor["body"] = "https://example.invalid/fake/releases/tag/manager-ci https://169.254.169.254/"
        _, calls = self.resolver(anchor, published())
        self.assertEqual([ANCHOR, API], calls)

    def test_credentials_query_and_unknown_release_host_rejected(self):
        for page in (PAGE + "?x=1", PAGE + "#fragment", PAGE.replace("https://", "https://user:pass@"),
                     PAGE.replace("codeberg.org", "localhost"), PAGE.replace("codeberg.org", "codeberg.org:8443")):
            with self.subTest(page=page), self.assertRaises(ReleaseError):
                release_api(page, "manager-ci")

    def test_nonmatching_asset_host_rejected(self):
        release = published()
        release["assets"][0]["browser_download_url"] = release["assets"][0]["browser_download_url"].replace("codeberg.org", "example.invalid")
        with self.assertRaisesRegex(ReleaseError, "destination"):
            select_asset(release, PAGE, 35138, "manager-ci")

    def test_arm64_precedes_universal_and_debug_is_excluded(self):
        release = published()
        arm64 = release["assets"][0]
        universal = {key: value.replace("arm64-v8a", "universal") if isinstance(value, str) else value
                     for key, value in arm64.items()}
        debug = {key: value.replace("-release.apk", "-debug.apk") if isinstance(value, str) else value
                 for key, value in arm64.items()}
        release["assets"] = [debug, universal, arm64]
        self.assertEqual(arm64["name"], select_asset(release, PAGE, 35138, "manager-ci")["name"])

    def test_all_permanent_http_failures_are_not_a_ci_sync_retry(self):
        with self.assertRaises(ReleaseError) as error:
            self.resolver(ReleaseError("HTTP 403: frozen"), ReleaseError("HTTP 403: unavailable"))
        self.assertFalse(error.exception.transient)

    def test_http_403_is_not_retried_three_times(self):
        error = HTTPError(API, 403, "Forbidden", {}, BytesIO(b'{"errmsg":"Repo frozen"}'))
        with patch("resolve_sukisu_ci.urlopen", side_effect=error) as network:
            with self.assertRaisesRegex(ReleaseError, "HTTP 403") as failure:
                fetch_json(API)
            self.assertFalse(failure.exception.transient)
            self.assertEqual(1, network.call_count)


class APKTests(unittest.TestCase):
    @staticmethod
    def manifest(version=35138, package="com.sukisu.nova"):
        strings = ["manifest", "package", package, "versionCode"]
        offsets, encoded = [], b""
        for text in strings:
            offsets.append(len(encoded))
            raw = text.encode("utf-8")
            encoded += bytes([len(text), len(raw)]) + raw + b"\0"
        pool = struct.pack("<HHIIIIII", 1, 28, 28 + 4 * len(strings) + len(encoded),
                           len(strings), 0, 0x100, 28 + 4 * len(strings), 0)
        pool += struct.pack("<IIII", *offsets) + encoded
        attrs = struct.pack("<IIIHBBI", 0xffffffff, 1, 2, 8, 0, 3, 2)
        attrs += struct.pack("<IIIHBBI", 0xffffffff, 3, 0xffffffff, 8, 0, 0x10, version)
        node = struct.pack("<HHIII", 0x102, 16, 36 + len(attrs), 0, 0xffffffff)
        node += struct.pack("<IIHHHHHH", 0xffffffff, 0, 20, 20, 2, 0, 0, 0) + attrs
        return struct.pack("<HHI", 3, 8, 8 + len(pool) + len(node)) + pool + node

    def test_size_hash_and_android_zip_members(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "Manager.apk"
            with zipfile.ZipFile(path, "w") as apk:
                apk.writestr("AndroidManifest.xml", self.manifest())
                apk.writestr("classes.dex", b"fixture dex")
            release = {"version": 35138, "asset": {"name": path.name, "size": path.stat().st_size, "sha256": ""}}
            digest = verify(path, release)
            self.assertEqual(64, len(digest))
            release["asset"]["size"] += 1
            with self.assertRaisesRegex(ValueError, "size"):
                verify(path, release)
            release["asset"]["size"] -= 1
            release["asset"]["sha256"] = "0" * 64
            with self.assertRaisesRegex(ValueError, "SHA256"):
                verify(path, release)

    def test_actual_manifest_package_and_version_must_match(self):
        for manifest in (self.manifest(35137), self.manifest(package="com.example.other")):
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "Manager.apk"
                with zipfile.ZipFile(path, "w") as apk:
                    apk.writestr("AndroidManifest.xml", manifest)
                    apk.writestr("classes.dex", b"dex")
                with self.assertRaisesRegex(ValueError, "identity/version mismatch"):
                    verify(path, {"version": 35138, "asset": {"name": path.name, "size": path.stat().st_size}})

    def test_html_challenge_page_is_not_an_apk(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "Manager.apk"
            path.write_bytes(b"<html>Cookie monster!</html>")
            with self.assertRaises(zipfile.BadZipFile):
                verify(path, {"asset": {"name": path.name, "size": path.stat().st_size}})


if __name__ == "__main__":
    unittest.main()
