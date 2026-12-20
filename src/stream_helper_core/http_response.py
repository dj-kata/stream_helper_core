"""JSON and file responses for application-owned HTTP routes.

Response logic adapted from INFINITAS打鍵カウンタ (Apache-2.0).
See README for the source revision and bundled license.
"""

from __future__ import annotations

import json
import mimetypes
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler
from pathlib import Path


class HTTPResponseHandler(BaseHTTPRequestHandler):
    """Response helpers only; subclasses own routing and access policy."""

    def send_body(
        self,
        status: HTTPStatus,
        body: bytes,
        content_type: str,
        cache_control: str | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        if cache_control:
            self.send_header("Cache-Control", cache_control)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, data: dict) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_body(
            HTTPStatus.OK, body, "application/json; charset=utf-8",
            cache_control="no-store",
        )

    def send_file(self, path: Path, *, cache_control: str = "no-cache") -> None:
        """Send a path already selected by the caller, not a request path."""
        if not path.is_file():
            self.send_json_error(HTTPStatus.NOT_FOUND, "file not found")
            return

        body = path.read_bytes()
        content_type = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        if path.suffix.lower() == ".html":
            content_type = "text/html; charset=utf-8"
        self.send_body(HTTPStatus.OK, body, content_type, cache_control=cache_control)

    def send_json_error(self, status: HTTPStatus, message: str) -> None:
        body = json.dumps({"error": message}, ensure_ascii=False).encode("utf-8")
        self.send_body(status, body, "application/json; charset=utf-8")

    def try_send_json_error(self, status: HTTPStatus, message: str) -> None:
        """Send an error unless the client has already disconnected."""
        try:
            self.send_json_error(status, message)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            pass
