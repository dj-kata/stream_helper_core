import asyncio
from importlib.util import find_spec
import json
from threading import Event, Thread
import unittest
from unittest.mock import AsyncMock, Mock, patch

from stream_helper_core.state_publisher import StatePublisher
from stream_helper_core.websocket import WebSocketServer


class Peer:
    def __init__(self, slow=False):
        self.gate = asyncio.Event()
        if not slow:
            self.gate.set()
        self.started = asyncio.Event()
        self.sent = []
        self.close = AsyncMock()
        self.busy = False

    async def send(self, message):
        assert not self.busy
        self.busy = True
        self.started.set()
        await self.gate.wait()
        self.sent.append(json.loads(message))
        self.busy = False


async def until(condition):
    async with asyncio.timeout(2):
        while not condition():
            await asyncio.sleep(.001)


class StateTests(unittest.IsolatedAsyncioTestCase):
    def make(self, **kwargs):
        pub = StatePublisher(["a", "b"], **kwargs)
        self.addAsyncCleanup(pub.aclose)
        return pub

    async def test_sync(self):
        pub = self.make()
        pub.publish("a", 0)
        peer = Peer(True)
        pub.attach(peer, ["a"])
        await until(peer.started.is_set)
        pub.publish("a", 1)
        peer.gate.set()
        await until(lambda: len(peer.sent) >= 2)
        self.assertEqual(peer.sent, [0, 1])

    async def test_select_replay_reconnect_and_encoding(self):
        encode = Mock(side_effect=lambda k, v: json.dumps(v))
        pub = self.make(encode=encode)
        value = {}
        pub.publish("a", value)
        value["later"] = True
        pub.publish("b", 2)
        with self.assertRaises(TypeError):
            pub.publish("a", object())
        for _ in range(2):
            peer = Peer()
            pub.attach(peer, ["a"])
            await until(lambda: peer.sent)
            pub.replay(peer)
            await until(lambda: len(peer.sent) == 2)
            self.assertEqual(peer.sent, [{}, {}])
            await pub.detach(peer)
            await pub.detach(peer)
        self.assertEqual(encode.call_count, 3)

    async def test_slow(self):
        pub = self.make()
        slow, fast = Peer(True), Peer()
        pub.publish("a", 0)
        for peer in (slow, fast):
            pub.attach(peer, ["a"])
        await until(slow.started.is_set)
        for i in range(1, 100):
            pub.publish("a", i)
            await asyncio.sleep(0)
        await until(lambda: fast.sent[-1:] == [99])
        slow.gate.set()
        await until(lambda: len(slow.sent) >= 2)
        self.assertEqual(slow.sent, [0, 99])

    async def test_thread(self):
        pub = self.make()
        peer = Peer()
        pub.attach(peer, ["a"])
        loop = asyncio.get_running_loop()
        with patch.object(loop, "call_soon_threadsafe", wraps=loop.call_soon_threadsafe) as reserve:
            def run():
                for i in range(10000):
                    pub.publish("a", i)
            t = Thread(target=run)
            t.start()
            t.join()
            self.assertEqual(reserve.call_count, 1)
            self.assertEqual(len(pub._pending.items), 1)
        await until(lambda: peer.sent)
        self.assertEqual(peer.sent, [9999])

    async def test_fifo(self):
        pub = self.make()
        peer = Peer()
        pub.attach(peer, ["a", "b"])
        for i in (1, 1, 2, 1):
            pub.publish("a", i, ordered=True, group=str(i))
        pub.publish("b", 0)
        await until(lambda: len(peer.sent) >= 4)
        self.assertEqual(peer.sent, [1, 2, 1, 0])

    async def test_limits(self):
        pub = self.make(limit=16)
        fast, slow = Peer(), Peer(True)
        for p in (fast, slow):
            pub.attach(p, ["a"])
        for i in range(16):
            self.assertTrue(pub.publish("a", i, ordered=True))
        self.assertFalse(pub.publish("a", 16, ordered=True))
        await until(slow.started.is_set)
        await until(lambda: fast.sent == [16])
        for i in range(17, 34):
            pub.publish("a", i, ordered=True)
            await until(lambda: fast.sent[-1] == i)
        await until(lambda: slow.close.await_count)
        self.assertEqual(pub.client_count, 1)

    async def test_timeout_failure_and_stop(self):
        pub = self.make(timeout=.02)
        for peer in (Peer(True), Peer()):
            if peer.gate.is_set():
                peer.send = AsyncMock(side_effect=OSError)
            pub.attach(peer, ["a"])
            pub.publish("a", 1)
            await until(lambda: peer.close.await_count)
            self.assertEqual(pub.client_count, 0)
        peer = Peer(True)
        pub.attach(peer, ["a"])
        await until(peer.started.is_set)
        await pub.aclose()
        await pub.aclose()
        self.assertFalse(pub.publish("a", 3))
        self.assertFalse(pub.client_count)
        self.assertFalse(pub._tasks)

    @unittest.skipUnless(find_spec("websockets"), "requires websockets")
    async def test_server_hooks(self):
        from websockets.asyncio.client import connect
        pub = self.make()
        disconnected = AsyncMock(side_effect=pub.detach)

        async def accept(peer):
            if peer.path == "/?allow":
                pub.attach(peer, ["a"])
            else:
                await peer.close(1008, "denied")

        server = WebSocketServer(0, on_connect=accept, on_disconnect=disconnected)
        for path in ("/", "/?allow"):
            async with server:
                client = await connect(f"ws://127.0.0.1:{server.bound_port}{path}")
                if path == "/":
                    await client.wait_closed()
                    self.assertEqual(client.close_code, 1008)
                    self.assertEqual(server.client_count, 0)
                else:
                    pub.publish("a", 7)
                    self.assertEqual(await asyncio.wait_for(client.recv(), 2), "7")
            self.assertEqual(pub.client_count, 0)
        self.assertEqual(disconnected.await_count, 2)
        for error in (RuntimeError, asyncio.CancelledError):
            server = WebSocketServer(0, on_connect=AsyncMock(side_effect=error),
                                     on_disconnect=disconnected)
            with self.assertRaises(error):
                await server._handle(Mock())
        self.assertEqual(disconnected.await_count, 4)

    async def test_inline_drain_preserves_reservation_and_order(self):
        pub = self.make()
        peer = Peer(True)
        pub.publish("a", 0)
        pub.attach(peer, ["a", "b"])
        await until(peer.started.is_set)
        pub.publish("a", -1)  # Reserve a drain before replay.
        pub.publish("a", 1)
        pub.publish("b", 2)
        pub.publish("a", 3)
        pub.replay(peer)
        pub.publish("a", 4)
        await until(lambda: not pub._pending.items)
        peer.gate.set()
        await until(lambda: len(peer.sent) >= 3)
        self.assertEqual(peer.sent, [0, 4, 2])

    async def test_concurrent_shutdown(self):
        pub = self.make()
        peer = Peer(True)
        pub.attach(peer, ["a"])
        pub.publish("a", None)
        await until(peer.started.is_set)
        await asyncio.gather(pub.detach(peer), pub.aclose(), pub.aclose())
        self.assertEqual(pub.client_count, 0)
        self.assertFalse(pub._tasks)

    async def test_overlapping_publish_uses_post_encode_admission_order(self):
        entered, release = Event(), Event()

        def encode(key, value):
            if value == "old":
                entered.set()
                if not release.wait(5):
                    raise TimeoutError("old encoder was not released")
            return json.dumps(value)

        pub = self.make(encode=encode)
        existing, late = Peer(), Peer()
        pub.attach(existing, ["a"])
        old = asyncio.create_task(asyncio.to_thread(pub.publish, "a", "old"))
        try:
            self.assertTrue(await asyncio.to_thread(entered.wait, 2))
            self.assertTrue(await asyncio.to_thread(pub.publish, "a", "new"))
            await until(lambda: existing.sent == ["new"])
        finally:
            release.set()
            accepted = await old
        self.assertTrue(accepted)
        await until(lambda: existing.sent == ["new", "old"])
        pub.attach(late, ["a"])
        await until(lambda: late.sent)
        self.assertEqual(late.sent, ["old"])
