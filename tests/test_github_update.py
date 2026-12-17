from contextlib import nullcontext
import hashlib
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import Mock

from stream_helper_core.github_update import (
    DigestMismatchError, GitHubReleases, GitHubUpdateError, download_verified_asset,
)

ROOT = "https://github.com/owner/game-tool/releases/"
ZIP = "game-tool.zip"
ASSET = ROOT + "download/v.2.0/" + ZIP
DATA = b"mock archive bytes"
DIGEST = f"sha256:{hashlib.sha256(DATA).hexdigest()}"


def release(tag, *, prerelease=False, draft=False, assets=()):
    return {"tag_name": tag, "body": "Notes", "prerelease": prerelease, "draft": draft, "assets": assets}


def metadata(**change):
    return {"name": ZIP, "state": "uploaded", "browser_download_url": ASSET, "digest": DIGEST, **change}


@skipUnless(find_spec("packaging"), "updates extra is not installed")
class ReleaseTests(TestCase):
    def setUp(self):
        self.get = Mock()
        self.releases = GitHubReleases("owner", "game-tool", get=self.get)

    def test_stable_check_uses_github_latest_and_rejects_prereleases(self):
        response = self.get.return_value
        response.json.return_value = release("v.2.0")
        self.assertEqual(self.releases.latest()["tag_name"], "v.2.0")
        self.assertTrue(self.get.call_args.args[0].endswith("/releases/latest"))
        for tag, flagged in (("v.2.0", True), ("v.2.0-rc.1", False)):
            response.json.return_value = release(tag, prerelease=flagged)
            with self.assertRaises(GitHubUpdateError):
                self.releases.latest()

    def test_preview_selects_newest_and_does_not_fall_back_to_old_asset(self):
        self.get.return_value.json.return_value = [
            release("v.2.0", assets=[metadata()]),
            release("v2.1-rc.1", prerelease=True),
            release("v9.2-rc.1", draft=True),
            release("not a version"),
        ]
        selected = self.releases.latest(include_prereleases=True)
        result = self.releases.inspect(selected, current_version="1.0", asset_name=ZIP)
        self.assertEqual(result.tag, "v2.1-rc.1")
        self.assertTrue(result.newer)
        self.assertTrue(result.prerelease)
        self.assertEqual(result.notes, "Notes")
        self.assertIsNone(result.asset)

    def test_asset_must_be_uploaded_with_matching_repository_tag_filename_and_digest(self):
        invalid = [
            metadata(state="starter"), metadata(digest="sha256:short"),
            metadata(browser_download_url=ASSET.replace("/owner/", "/another/")),
            metadata(browser_download_url=ASSET.replace("v.2.0", "v.1.0")),
            metadata(browser_download_url=ASSET.replace("game-tool.zip", "other.zip")),
        ]
        for option in invalid:
            with self.subTest(option=option):
                result = self.releases.inspect(release("v.2.0", assets=[option]),
                                               current_version="1.0", asset_name=ZIP)
                self.assertTrue(result.newer)
                self.assertEqual(result.notes, "Notes")
                self.assertIsNone(result.asset)
        matches = [*invalid, metadata(digest="sha256:" + DIGEST[7:].upper())]
        result = self.releases.inspect(release("v.2.0", assets=matches),
                                       current_version="2.0rc1", asset_name=ZIP)
        self.assertEqual(result.asset.url, ASSET)
        self.assertEqual(result.asset.digest, DIGEST)
        self.assertEqual(result.page_url, ROOT + "tag/v.2.0")


class DownloadTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.destination = Path(temp.name) / ZIP
        self.get = Mock()

    def response(self, *, status_code=200, headers=None, chunks=(DATA,)):
        response = Mock(status_code=status_code, headers=headers or {})
        response.iter_content.return_value = chunks
        return nullcontext(response)

    def test_download_verifies_then_replaces_and_reports_progress(self):
        self.destination.write_bytes(b"old asset")
        domain = "https://release-assets.githubusercontent.com/asset"
        self.get.side_effect = [
            self.response(status_code=302, headers={"Location": domain}),
            self.response(headers={"Content-Length": str(len(DATA))}, chunks=(DATA[:5], b"", DATA[5:])),
        ]
        seen = []

        def progress(downloaded, total):
            self.assertEqual(self.destination.read_bytes(), b"old asset")
            seen.append((downloaded, total))

        self.assertEqual(download_verified_asset(
            ASSET, self.destination, DIGEST, get=self.get, on_progress=progress,
        ), self.destination)
        self.assertEqual(seen, [(5, len(DATA)), (len(DATA), len(DATA))])
        self.assertEqual(self.destination.read_bytes(), DATA)
        self.assertEqual([call.args[0] for call in self.get.call_args_list], [ASSET, domain])
        self.assertEqual(list(self.destination.parent.iterdir()), [self.destination])

    def test_wrong_digest_leaves_existing_file_and_cleans_partial_file(self):
        self.destination.write_bytes(b"old asset")
        self.get.return_value = self.response(chunks=(b"unexpected content",))
        with self.assertRaisesRegex(DigestMismatchError, "SHA-256"):
            download_verified_asset(ASSET, self.destination, DIGEST, get=self.get)
        self.assertEqual(self.destination.read_bytes(), b"old asset")
        self.assertEqual(list(self.destination.parent.iterdir()), [self.destination])

    def test_rejects_untrusted_redirect_before_fetching_it(self):
        self.get.return_value = self.response(status_code=302, headers={"Location": "https://example.test/file"})
        with self.assertRaisesRegex(GitHubUpdateError, "untrusted"):
            download_verified_asset(ASSET, self.destination, DIGEST, get=self.get)
        self.get.assert_called_once()
        self.assertFalse(self.destination.exists())

    def test_cleans_partial_file_on_a_stream_error(self):
        def chunks():
            yield b"first"
            raise OSError("connection lost")

        self.get.return_value = self.response(chunks=chunks())
        with self.assertRaisesRegex(OSError, "connection lost"):
            download_verified_asset(ASSET, self.destination, DIGEST, get=self.get)
        self.assertEqual(list(self.destination.parent.iterdir()), [])

    def test_missing_digest_does_not_make_a_request(self):
        with self.assertRaisesRegex(GitHubUpdateError, "SHA-256"):
            download_verified_asset(ASSET, self.destination, "", get=self.get)
        self.get.assert_not_called()
