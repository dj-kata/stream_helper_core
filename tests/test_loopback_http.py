"""Exercise the HTTP primitives over a local socket."""

from contextlib import redirect_stderr
from functools import partial
from http.client import HTTPConnection
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest

from stream_helper_core.loopback_http import LoopbackHTTPServer, NoCacheStaticRequestHandler


class LoopbackHTTPServerTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        Path(self.directory.name, "overlay.html").write_text("overlay", encoding="utf-8")
        self.handler = partial(NoCacheStaticRequestHandler, directory=self.directory.name)
        self.server = LoopbackHTTPServer(0, self.handler)
        self.addCleanup(self.server.server_close)
        self.thread = Thread(target=self.server.serve_forever, args=(0.05,), daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_server)

    def stop_server(self):
        self.server.shutdown()
        self.thread.join(timeout=2.0)
        self.assertFalse(self.thread.is_alive())

    def test_binds_to_ipv4_loopback_only(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")

    def test_occupied_port_cannot_be_reused(self):
        with self.assertRaises(OSError):
            with LoopbackHTTPServer(self.server.server_port, self.handler):
                self.fail("an occupied port was reused")

    def test_serves_files_without_caching_or_logging_access(self):
        client = HTTPConnection("127.0.0.1", self.server.server_port, timeout=2.0)
        self.addCleanup(client.close)
        stderr = StringIO()
        with redirect_stderr(stderr):
            client.request("GET", "/overlay.html")
            response = client.getresponse()
            self.assertEqual(response.status, 200)
            self.assertEqual(response.getheader("Cache-Control"), "no-cache")
            self.assertEqual(response.read(), b"overlay")
        self.assertEqual(stderr.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
