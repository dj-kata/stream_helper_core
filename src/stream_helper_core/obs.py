"""Synchronous OBS WebSocket v5 requests, without app-specific scene rules."""

from __future__ import annotations

import logging
from collections.abc import Callable
from threading import RLock
from typing import Any

logger = logging.getLogger(__name__)


class OBSUnavailableError(RuntimeError):
    """The OBS extra is not installed."""


class OBSConnectionError(ConnectionError):
    """There is no usable OBS connection."""


class _Password(str):
    # obsws-python 1.x sometimes formats the constructor password in its logs.
    # Authentication still uses the original string value.
    def __format__(self, _spec: str) -> str:
        return "<redacted>"

    def __repr__(self) -> str:
        return "'<redacted>'"


def _load_backend() -> tuple[Callable[..., Any], tuple[type[Exception], ...]]:
    try:
        from obsws_python import ReqClient
        from obsws_python.error import OBSSDKTimeoutError
        from websocket import WebSocketConnectionClosedException, WebSocketTimeoutException
    except ImportError as exc:
        raise OBSUnavailableError(
            "Install stream-helper-core[obs] to send OBS WebSocket requests."
        ) from exc
    return ReqClient, (
        OBSSDKTimeoutError, WebSocketConnectionClosedException, WebSocketTimeoutException,
    )


class OBSClient:
    """A serialized request connection usable from ordinary Python threads.

    Calls block up to the backend timeout. Reconnection is explicit: a failed
    request is never retried automatically because OBS may already have applied it.
    """

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 4455,
        password: str = "",
        timeout: float = 5,
        *,
        client_factory: Callable[..., Any] | None = None,
    ):
        self._host = host
        self._port = port
        self._password = _Password(password)
        self._timeout = timeout
        self._factory = client_factory
        self._client: Any = None
        self._transport_errors: tuple[type[Exception], ...] = (OSError,)
        self._lock = RLock()

    @property
    def is_connected(self) -> bool:
        """Return the last-known state; get_version() actively checks the socket."""
        with self._lock:
            return self._client is not None

    def connect(self) -> None:
        """Open an OBS v5 connection and verify it with GetVersion."""
        with self._lock:
            if self._client is not None:
                return
            factory = self._factory
            if factory is None:
                factory, errors = _load_backend()
                self._transport_errors = (OSError, *errors)
            candidate = None
            try:
                candidate = factory(
                    host=self._host, port=self._port,
                    password=self._password, timeout=self._timeout,
                )
                candidate.get_version()
            except Exception as exc:
                if candidate is not None:
                    self._close_backend(candidate)
                raise OBSConnectionError(
                    f"Could not connect to OBS at {self._host}:{self._port}."
                ) from exc
            self._client = candidate

    def disconnect(self) -> None:
        """Close the current connection, if any."""
        with self._lock:
            client, self._client = self._client, None
            if client is not None:
                self._close_backend(client)

    @staticmethod
    def _close_backend(client: Any) -> None:
        try:
            client.disconnect()
        except Exception:
            logger.debug("OBS connection cleanup failed")

    def reconnect(self) -> None:
        with self._lock:
            self.disconnect()
            self.connect()

    def __enter__(self) -> OBSClient:
        self.connect()
        return self

    def __exit__(self, *exc: object) -> None:
        self.disconnect()

    def _invoke(self, method: str, *args: object, **kwargs: object) -> Any:
        with self._lock:
            if self._client is None:
                raise OBSConnectionError("Not connected to OBS; call connect() first.")
            try:
                return getattr(self._client, method)(*args, **kwargs)
            except self._transport_errors as exc:
                self.disconnect()
                raise OBSConnectionError("The OBS connection was lost.") from exc

    def request(self, request_type: str, data: dict[str, Any] | None = None) -> Any:
        """Send an additional OBS v5 request by name and return raw response data."""
        return self._invoke("send", request_type, data, raw=True)

    def get_version(self) -> Any:
        return self._invoke("get_version")

    def list_scenes(self) -> list[dict[str, Any]]:
        return self._invoke("get_scene_list").scenes

    def list_scene_collections(self) -> list[str]:
        return self._invoke("get_scene_collection_list").scene_collections

    def list_scene_items(self, scene_name: str) -> list[dict[str, Any]]:
        return self._invoke("get_scene_item_list", scene_name).scene_items

    def list_group_items(self, group_name: str) -> list[dict[str, Any]]:
        return self._invoke("get_group_scene_item_list", group_name).scene_items

    def get_scene_item_id(self, scene_name: str, source_name: str) -> int:
        return self._invoke("get_scene_item_id", scene_name, source_name).scene_item_id

    def set_scene(self, scene_name: str) -> None:
        self._invoke("set_current_program_scene", scene_name)

    def set_scene_collection(self, collection_name: str) -> None:
        self._invoke("set_current_scene_collection", collection_name)

    def set_scene_item_enabled(self, scene_name: str, item_id: int, enabled: bool) -> None:
        self._invoke("set_scene_item_enabled", scene_name, item_id, enabled)

    def set_input_settings(
        self, input_name: str, settings: dict[str, Any], *, overlay: bool = True,
    ) -> None:
        self._invoke("set_input_settings", input_name, settings, overlay)

    def set_text(self, input_name: str, text: str) -> None:
        self.set_input_settings(input_name, {"text": text})

    def save_source_screenshot(
        self, source_name: str, image_format: str, file_path: str,
        width: int | None = None, height: int | None = None, quality: int = 100,
    ) -> None:
        self._invoke(
            "save_source_screenshot", source_name, image_format, file_path,
            width, height, quality,
        )
