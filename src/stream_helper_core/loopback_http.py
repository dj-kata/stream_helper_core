"""HTTP building blocks for serving local browser sources."""

from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer


class NoCacheStaticRequestHandler(SimpleHTTPRequestHandler):
    """Serve files without caching or routine access logs."""

    def end_headers(self):
        self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def log_message(self, _format, *args):
        pass


class LoopbackHTTPServer(ThreadingHTTPServer):
    """Listen only on IPv4 loopback and reject occupied ports."""

    # On Windows, SO_REUSEADDR may allow two processes on the same port.
    allow_reuse_address = False
    allow_reuse_port = False
    daemon_threads = True
    block_on_close = False

    def __init__(self, port: int, request_handler):
        super().__init__(("127.0.0.1", port), request_handler)
