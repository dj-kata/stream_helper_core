import contextlib
from http import HTTPStatus
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch

from stream_helper_core.http_response import HTTPResponseHandler
from stream_helper_core.loopback_http import LoopbackHTTPServer


class HTTPResponseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        root = Path(directory.name)
        (root / "index.HTML").write_bytes("テスト".encode())
        (root / "song.png").write_bytes(b"\x00\x01")
        (root / "blob.local-test-unknown").write_bytes(b"data")
        (root / "folder").mkdir()

        class Handler(HTTPResponseHandler):
            def log_message(self, _format, *_args):
                pass

            def do_GET(self):
                if self.path == "/":
                    self.send_file(root / "index.HTML")
                elif self.path == "/json":
                    self.send_json({"title": "テスト"})
                elif self.path == "/image":
                    self.send_file(root / "song.png", cache_control="public, max-age=60")
                elif self.path == "/blob":
                    self.send_file(root / "blob.local-test-unknown", cache_control="")
                elif self.path == "/bytes":
                    self.send_body(HTTPStatus.ACCEPTED, b"", "application/octet-stream")
                elif self.path == "/missing":
                    self.send_file(root / "absent")
                elif self.path == "/folder":
                    self.send_file(root / "folder")
                elif self.path == "/stopping":
                    self.try_send_json_error(HTTPStatus.SERVICE_UNAVAILABLE, "server stopping")
                else:
                    self.send_json_error(HTTPStatus.NOT_FOUND, "対象なし")

        cls.server = LoopbackHTTPServer(0, Handler)
        cls.addClassCleanup(cls.server.server_close)
        thread = Thread(target=cls.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        cls.addClassCleanup(thread.join)
        cls.addClassCleanup(cls.server.shutdown)

    def request(self, path, method="GET"):
        with contextlib.closing(HTTPConnection(*self.server.server_address, timeout=3)) as connection:
            connection.request(method, path)
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read()

    def assert_response(self, path, status, body, content_type, cache=None):
        actual, headers, payload = self.request(path)
        self.assertEqual(actual, status)
        self.assertEqual(payload, body)
        self.assertEqual(headers["Content-Type"], content_type)
        self.assertEqual(headers["Content-Length"], str(len(body)))
        self.assertEqual(headers.get("Cache-Control"), cache)

    def test_html_and_json_preserve_cache_and_utf8(self):
        self.assert_response("/", 200, "テスト".encode(), "text/html; charset=utf-8", "no-cache")
        self.assert_response(
            "/json", 200, '{"title": "テスト"}'.encode(),
            "application/json; charset=utf-8", "no-store",
        )

    def test_file_cache_override_mime_guess_and_fallback(self):
        self.assert_response("/image", 200, b"\x00\x01", "image/png", "public, max-age=60")
        self.assert_response("/blob", 200, b"data", "application/octet-stream")

    def test_raw_bytes_allow_non_ok_status_and_empty_body(self):
        self.assert_response("/bytes", 202, b"", "application/octet-stream")

    def test_missing_file_or_directory_preserves_json_404(self):
        for url in ("/missing", "/folder"):
            with self.subTest(url=url):
                self.assert_response(url, 404, b'{"error": "file not found"}', "application/json; charset=utf-8")
        self.assert_response("/other", 404, '{"error": "対象なし"}'.encode(), "application/json; charset=utf-8")

    def test_shutdown_response(self):
        self.assert_response("/stopping", 503, b'{"error": "server stopping"}', "application/json; charset=utf-8")

    def test_default_http_protocol_error_is_unchanged(self):
        status, headers, _ = self.request("/", method="POST")
        self.assertEqual(status, 501)
        self.assertTrue(headers["Content-Type"].startswith("text/html"))

    def test_safe_error_only_swallows_disconnected_client(self):
        handler = object.__new__(HTTPResponseHandler)
        for error in (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            with self.subTest(error=error), patch.object(handler, "send_json_error", side_effect=error) as send:
                handler.try_send_json_error(HTTPStatus.SERVICE_UNAVAILABLE, "server stopping")
                send.assert_called_once_with(HTTPStatus.SERVICE_UNAVAILABLE, "server stopping")
        with patch.object(handler, "send_json_error", side_effect=OSError), self.assertRaises(OSError):
            handler.try_send_json_error(HTTPStatus.SERVICE_UNAVAILABLE, "server stopping")


if __name__ == "__main__":
    unittest.main()
