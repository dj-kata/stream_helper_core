"""Bounded, opt-in state delivery on an existing asyncio loop."""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from collections.abc import Callable, Coroutine, Iterable
from dataclasses import dataclass
import json
import logging
import math
import threading
from typing import Any

from .websocket import WebSocketPeer

logger = logging.getLogger(__name__)


def _json(key: str, value: object) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


@dataclass(frozen=True, slots=True)
class _Change:
    key: str
    payload: str | bytes
    ordered: bool = False
    group: str | None = None


class _Queue:
    """String slots preserve first insertion order. FIFO slots are unique."""

    def __init__(self, limit: int):
        self.items: OrderedDict[object, _Change] = OrderedDict()
        self.limit = limit
        self.count = 0

    def put(self, change: _Change) -> bool:
        key = change.key
        if not change.ordered:
            self.items[key] = change
            return True
        # A transition supersedes an earlier unsent ordinary value of this key.
        self.items.pop(key, None)
        if change.group is not None and self.items:
            slot = next(reversed(self.items))
            last = self.items[slot]
            if last.ordered and last.key == key and last.group == change.group:
                self.items[slot] = change
                return True
        if self.count >= self.limit:
            return False
        self.items[object()] = change
        self.count += 1
        return True

    def pop(self) -> _Change:
        _, change = self.items.popitem(last=False)
        if change.ordered:
            self.count -= 1
        return change


@dataclass
class _Subscription:
    keys: tuple[str, ...]
    queue: _Queue
    ready: asyncio.Event
    task: asyncio.Task | None = None


class StatePublisher:
    """Construct and manage on the server loop. Only publish is thread-safe.

    encode runs synchronously on the caller and must return immutable wire data.
    A missing entry in the latest map means no publication yet, even None is data.
    """

    def __init__(
        self, keys: Iterable[str], *,
        encode: Callable[[str, object], str | bytes] = _json,
        limit: int = 16, timeout: float = 2.0, close_code: int = 1013,
    ):
        self._keys = frozenset(keys)
        if not self._keys or any(type(key) is not str for key in self._keys):
            raise ValueError("expected a nonempty collection of string keys")
        if type(limit) is not int or limit < 1 or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("limit and timeout must be positive")
        self._loop = asyncio.get_running_loop()
        self._encode = encode
        self._limit = limit
        self._timeout = timeout
        self._code = close_code
        self._lock = threading.Lock()
        self._closed = False
        self._scheduled = False
        self._pending = _Queue(limit)
        # Loop-owned cache: attach/replay flush pending work before reading it.
        self._latest: dict[str, _Change] = {}
        self._subscriptions: dict[WebSocketPeer, _Subscription] = {}
        self._tasks: set[asyncio.Task] = set()

    @property
    def client_count(self) -> int:
        return len(self._subscriptions)

    def publish(self, key: str, value: object, *, ordered: bool = False,
                group: str | None = None) -> bool:
        """False means closed or FIFO overflow (latest state still accepted on overflow)."""
        if type(key) is not str or key not in self._keys:
            raise KeyError(key)
        if group is not None and (type(group) is not str or not ordered):
            raise ValueError("group requires an ordered update and a string")
        with self._lock:
            if self._closed:
                return False
        payload = self._encode(key, value)
        if type(payload) not in (str, bytes):
            raise TypeError("encode must return str or bytes")
        change = _Change(key, payload, bool(ordered), group)
        with self._lock:
            if self._closed:
                return False
            accepted = self._pending.put(change)
            if not accepted:
                # Collapse the entire unsent batch to one snapshot per key.
                snapshot = _Queue(self._limit)
                for item in self._pending.items.values():
                    snapshot.put(_Change(item.key, item.payload))
                snapshot.put(_Change(key, payload))
                self._pending = snapshot
            if not self._scheduled:
                self._scheduled = True
                self._loop.call_soon_threadsafe(self._drain, True)
            return accepted

    def _drain(self, scheduled: bool = False) -> None:
        # Inline drains leave the existing reservation live for later publishers.
        with self._lock:
            if scheduled:
                self._scheduled = False
            batch, self._pending = self._pending, _Queue(self._limit)
        for change in batch.items.values():
            self._latest[change.key] = _Change(change.key, change.payload)
            for peer, sub in tuple(self._subscriptions.items()):
                if change.key not in sub.keys:
                    continue
                if sub.queue.put(change):
                    sub.ready.set()
                else:
                    self._remove(peer)
                    self._spawn(self._close_peer(peer))

    def _spawn(self, work: Coroutine[Any, Any, None]) -> asyncio.Task:
        task = self._loop.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    def attach(self, peer: WebSocketPeer, keys: Iterable[str]) -> None:
        """Call after authorization. No await between snapshot and live delivery."""
        selected = tuple(dict.fromkeys(keys))
        if self._closed or peer in self._subscriptions:
            raise RuntimeError("closed publisher or duplicate attachment")
        if not self._keys.issuperset(selected):
            raise KeyError("unknown subscription key")
        self._drain()
        sub = _Subscription(selected, _Queue(self._limit), asyncio.Event())
        self._subscriptions[peer] = sub
        self._snapshot(sub)
        sub.task = self._spawn(self._send(peer, sub))

    def _snapshot(self, sub: _Subscription) -> None:
        for key in sub.keys:
            if key in self._latest:
                sub.queue.put(self._latest[key])
        sub.ready.set()

    def replay(self, peer: WebSocketPeer) -> None:
        self._drain()
        if peer in self._subscriptions:
            self._snapshot(self._subscriptions[peer])

    def _remove(self, peer: WebSocketPeer) -> asyncio.Task | None:
        sub = self._subscriptions.pop(peer, None)
        if sub is not None:
            sub.queue.items.clear()
            if sub.task is not None and sub.task is not asyncio.current_task():
                sub.task.cancel()
                return sub.task
        return None

    async def detach(self, peer: WebSocketPeer) -> None:
        task = self._remove(peer)
        if task is not None:
            await asyncio.gather(task, return_exceptions=True)

    async def _close_peer(self, peer: WebSocketPeer) -> None:
        try:
            async with asyncio.timeout(self._timeout):
                await peer.close(self._code, "state delivery unavailable")
        except Exception:
            logger.debug("State peer close failed", exc_info=True)

    async def _send(self, peer: WebSocketPeer, sub: _Subscription) -> None:
        try:
            while self._subscriptions.get(peer) is sub:
                await sub.ready.wait()
                sub.ready.clear()
                while sub.queue.items:
                    change = sub.queue.pop()
                    async with asyncio.timeout(self._timeout):
                        await peer.send(change.payload)
        except Exception:
            logger.debug("State send failed", exc_info=True)
            if self._subscriptions.get(peer) is sub:
                self._remove(peer)
                await self._close_peer(peer)
        finally:
            if self._subscriptions.get(peer) is sub:
                self._remove(peer)

    async def aclose(self) -> None:
        """Discard pending work without stopping the server's event loop."""
        with self._lock:
            self._closed = True
            self._pending = _Queue(self._limit)
        self._latest.clear()
        for peer in tuple(self._subscriptions):
            self._remove(peer)
        tasks = self._tasks.difference({asyncio.current_task()})
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
