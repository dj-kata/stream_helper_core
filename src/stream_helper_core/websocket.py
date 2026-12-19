"""Async WebSocket transport for browser overlays, without an app protocol."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Sequence
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from websockets.asyncio.server import Server, ServerConnection


class WebSocketUnavailableError(RuntimeError):
    """The WebSocket extra is not installed."""


class WebSocketPeer:
    """A connected browser or other client."""

    def __init__(self, connection: ServerConnection):
        self._connection = connection
        self._closing = False

    @property
    def path(self) -> str:
        """Request target, including the query string."""
        return self._connection.request.path

    async def close(self, code: int = 1000, reason: str = "") -> None:
        self._closing = True
        await self._connection.close(code, reason)

    @property
    def remote_address(self) -> object:
        return self._connection.remote_address

    async def send(self, message: str | bytes) -> None:
        """Send a text or binary message to this client alone."""
        await self._connection.send(message)

    async def send_json(self, value: object) -> None:
        await self.send(json.dumps(value, ensure_ascii=False, allow_nan=False))


class WebSocketServer:
    """Manage WebSocket connections on the calling asyncio event loop.

    A browser must match an explicitly allowed Origin. The default accepts only
    clients without an Origin header. Initial sync and inbound messages are app
    policy; async hooks should finish promptly to allow graceful shutdown.
    """

    def __init__(
        self,
        port: int,
        *,
        host: str = "127.0.0.1",
        origins: Sequence[str | None] | None = (None,),
        on_connect: Callable[[WebSocketPeer], Awaitable[None]] | None = None,
        on_disconnect: Callable[[WebSocketPeer], Awaitable[None]] | None = None,
        on_message: Callable[[WebSocketPeer, str | bytes], Awaitable[None]] | None = None,
    ):
        if not host:
            raise ValueError("host must be an explicit bind address")
        self._host = host
        self._port = port
        self._origins = None if origins is None else tuple(origins)
        self._on_connect = on_connect
        self._on_disconnect = on_disconnect
        self._on_message = on_message
        self._server: Server | None = None
        self._lifecycle = asyncio.Lock()
        self._peers: set[WebSocketPeer] = set()

    @property
    def bound_port(self) -> int | None:
        """Return the bound port, including the port selected for an input of 0."""
        if self._server is not None and self._server.sockets:
            return self._server.sockets[0].getsockname()[1]
        return None

    @property
    def client_count(self) -> int:
        return len(self._peers)

    async def start(self) -> None:
        """Bind and listen; socket errors are reported to the caller."""
        async with self._lifecycle:
            if self._server is not None:
                return
            try:
                from websockets.asyncio.server import serve
            except ImportError as exc:
                raise WebSocketUnavailableError(
                    "Install stream-helper-core[websocket] to serve WebSockets."
                ) from exc
            self._server = await serve(
                self._handle, self._host, self._port, origins=self._origins,
                close_timeout=3,
            )

    async def stop(self) -> None:
        """Close the listener and its clients. The same instance can be restarted."""
        async with self._lifecycle:
            if self._server is not None:
                self._server.close()
                await self._server.wait_closed()
                self._server = None

    async def __aenter__(self) -> WebSocketServer:
        await self.start()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.stop()

    async def _handle(self, connection: ServerConnection) -> None:
        from websockets.exceptions import ConnectionClosed

        peer = WebSocketPeer(connection)
        try:
            if self._on_connect is not None:
                await self._on_connect(peer)
            if peer._closing or connection.close_code is not None:
                return
            self._peers.add(peer)
            async for message in connection:
                if self._on_message is not None:
                    await self._on_message(peer, message)
        except ConnectionClosed:
            pass
        finally:
            self._peers.discard(peer)
            if self._on_disconnect is not None:
                await self._on_disconnect(peer)

    async def broadcast(self, message: str | bytes) -> int:
        """Send to each ready client; return the count whose send completed."""
        peers = tuple(self._peers)
        if not peers:
            return 0
        from websockets.exceptions import ConnectionClosed

        async def send(peer: WebSocketPeer) -> bool:
            try:
                await peer.send(message)
            except ConnectionClosed:
                self._peers.discard(peer)
                return False
            return True

        return sum(await asyncio.gather(*(send(peer) for peer in peers)))

    async def broadcast_json(self, value: object) -> int:
        """Encode any JSON value once and broadcast it as a text message."""
        return await self.broadcast(json.dumps(value, ensure_ascii=False, allow_nan=False))
