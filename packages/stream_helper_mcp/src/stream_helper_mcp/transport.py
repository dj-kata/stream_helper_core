"""Live v1: one finite, read-only, preconnected IPv4 subscription per fetch."""
from __future__ import annotations

import asyncio
import json
import logging
import math
import socket

import websockets
from websockets.asyncio.client import ClientConnection, connect
from websockets.frames import Frame, OP_BINARY, OP_CLOSE, OP_CONT, OP_TEXT

_HOST = "127.0.0.1"
_SCREEN = ("screen",)
_FULL = ("screen", "select", "play", "result")
_TOPICS = {"get_status": _SCREEN, "get_capabilities": _SCREEN,
           "get_current_play": _FULL, "get_current_result": _FULL}
_CONNECT, _OBSERVE, _CLOSE = 2.0, 1.0, 1.0
_FRAMES, _TOTAL, _MESSAGE = 32, 65536, 16384
# No peer-controlled HTTP fields, close reasons or data in SDK debug logs.
_QUIET = logging.Logger("live")
_QUIET.disabled = True


class TransportError(RuntimeError):
    def __init__(self):
        super().__init__("LIVE_UNAVAILABLE")


class _Single(connect):
    def process_redirect(self, exc):
        # Defense in depth over websockets 16's sock= redirect refusal.
        return TransportError()


class _Bounded(ClientConnection):
    frames = size = messages = 0
    incomplete = rejected = False

    def process_event(self, event):
        # Count even fragmented and already buffered messages. Never raise
        # from an asyncio transport callback.
        if isinstance(event, Frame) and event.opcode != OP_CLOSE:
            self.frames += 1
            self.size += len(event.data)
            if self.frames > _FRAMES or self.size > _TOTAL or event.opcode == OP_BINARY:
                self.rejected = True
                self.transport.abort()
                return
            if event.opcode in (OP_TEXT, OP_CONT):
                self.incomplete = not event.fin
                self.messages += int(event.fin)
        super().process_event(event)


def _object(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise TransportError()
    return value


def _validate(value, depth=0):
    if depth > 12:
        raise TransportError()
    if isinstance(value, str):
        if len(value) > 1024:
            raise TransportError()
        value.encode("utf-8", "strict")
    elif isinstance(value, float) and not math.isfinite(value):
        raise TransportError()
    elif isinstance(value, dict):
        for key, child in value.items():
            _validate(key, depth + 1)
            _validate(child, depth + 1)
    elif isinstance(value, list):
        for child in value:
            _validate(child, depth + 1)


def _ocr_identity(screen, play):
    """Collection predicate, not authorization or wire/freshness validation."""
    s, p = screen["data"], play["data"]
    pid, sid = play.get("play_id"), play.get("session_id")
    if (s.get("mode") == "play" and s.get("capture_ready") is True
            and p.get("active") is True
            and isinstance(pid, str) and pid and isinstance(sid, str) and sid
            and (screen.get("session_id"), screen.get("play_id")) == (sid, pid)):
        return sid, pid
    return None


def _ocr_pending(play):
    data = play["data"]
    return (all(data.get(key) is False for key in ("valid", "score_valid", "ex_score_valid"))
            and all(key in data and data[key] is None
                    for key in ("score", "ex_score", "observed_at_ms")))


async def _observe(ws, topics, tool, on_play, game):
    rows, seen = [], {}
    wait_identity = deferred = None
    deadline = asyncio.get_running_loop().time() + _OBSERVE
    while True:
        if ws.rejected or asyncio.get_running_loop().time() >= deadline:
            raise TransportError()
        try:
            async with asyncio.timeout_at(deadline):
                raw = await ws.recv()
        except TimeoutError:
            if len(seen) == len(topics) and not ws.incomplete:
                return rows  # optional play → result transition wasn't observed
            raise
        if not isinstance(raw, str):
            raise TransportError()
        row = json.loads(raw, object_pairs_hook=_object)
        _validate(row)
        if not isinstance(row, dict) or row.get("type") not in topics:
            raise TransportError()
        if row["type"] == "play" and on_play is not None:
            on_play()
        rows.append(row)
        seen[row["type"]] = row
        if (tool == "get_current_play" and game == "sdvx" and deferred is None
                and "screen" in seen and "play" in seen):
            screen, play = seen["screen"], seen["play"]
            if (screen["data"].get("mode") == "play"
                    and screen["data"].get("capture_ready") is True
                    and screen.get("play_id") is None
                    and play["data"].get("active") is False and play.get("play_id")
                    and screen.get("session_id") == play.get("session_id")
                    and _ocr_pending(play)):
                deferred = (play["session_id"], play["play_id"])
        if deferred is not None:
            sid, pid = deferred
            # The publisher may send the two resumed topics in either
            # order. Keep the original deadline and never switch attempts.
            if (row.get("session_id") != sid
                    or (row["type"] == "screen" and (
                        row["data"].get("mode") != "play"
                        or row["data"].get("capture_ready") is not True
                        or row.get("play_id") not in (None, pid)))
                    or (row["type"] == "play" and row.get("play_id") != pid)):
                raise TransportError()
        if wait_identity is not None:
            # Reject intervening identity/capture changes even if a later
            # frame immediately restores the old screen. Never combine
            # an OCR update with the preceding play's initial snapshot.
            if (row.get("session_id") != wait_identity[0]
                    or _ocr_identity(seen["screen"], seen["play"]) != wait_identity):
                raise TransportError()
        if len(seen) != len(topics) or ws.messages > len(rows) or ws.incomplete:
            continue
        # Collection only. Identity, freshness and correlation belong to
        # the decoder; the set of topics isn't an atomic snapshot.
        if tool == "get_current_result":
            mode = seen["screen"]["data"].get("mode")
            if mode == "play" or (mode == "result" and (
                seen["play"]["data"].get("active") or seen["result"]["data"].get("status") == "inactive"
            )):
                continue
        elif tool == "get_current_play" and game == "sdvx":
            screen, play = seen["screen"], seen["play"]
            identity = _ocr_identity(screen, play)
            if deferred is not None and identity != deferred:
                continue
            if identity is not None and _ocr_pending(seen["play"]):
                wait_identity = identity
                continue
        return rows


class Transport:
    def __init__(self, iidx_port=8769, sdvx_port=8770):
        if (not all(type(p) is int and 1 <= p <= 65535 for p in (iidx_port, sdvx_port))
                or iidx_port == sdvx_port):
            raise ValueError("INVALID_PORT")
        self._ports = {"iidx": iidx_port, "sdvx": sdvx_port}
        self._active = 0

    async def fetch(self, game, tool, *, on_play=None) -> list[dict]:
        if (getattr(websockets, "__version__", None) != "16.0" or self._active >= 2
                or type(game) is not str or game not in self._ports
                or type(tool) is not str or tool not in _TOPICS):
            raise TransportError()
        self._active += 1
        try:
            async with asyncio.timeout(5):
                return await self._once(self._ports[game], tool, on_play, game)
        except Exception:
            pass
        finally:
            self._active -= 1
        raise TransportError()

    async def _once(self, port, tool, on_play, game):
        topics = _TOPICS[tool]
        uri = f"ws://{_HOST}:{port}/api/v1?topics={','.join(topics)}"
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        client = None
        try:
            sock.setblocking(False)
            async with asyncio.timeout(_CONNECT):
                await asyncio.get_running_loop().sock_connect(sock, (_HOST, port))
                client = _Single(
                    uri, sock=sock, proxy=None, compression=None, origin=None,
                    logger=_QUIET, ping_interval=None, max_size=_MESSAGE,
                    max_queue=_FRAMES, open_timeout=None, close_timeout=_CLOSE,
                    create_connection=_Bounded,
                )
                ws = await client
            rows = await _observe(ws, topics, tool, on_play, game)
            async with asyncio.timeout(_CLOSE):
                await ws.close()
            if ws.rejected or ws.incomplete or ws.messages != len(rows) or ws.close_code not in (1000, 1001):
                raise TransportError()
            return rows
        finally:
            connection = getattr(client, "connection", None)
            if connection is None:
                sock.close()
            else:
                connection.transport.abort()
