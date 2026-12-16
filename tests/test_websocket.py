import asyncio
from importlib.util import find_spec
import json
import logging
import unittest
from unittest.mock import patch

from stream_helper_core.websocket import WebSocketServer


@unittest.skipUnless(find_spec("websockets"), "websocket extra is not installed")
class WebSocketTests(unittest.IsolatedAsyncioTestCase):
    async def test_browser_handshake_snapshot_and_broadcast(self):
        from websockets.asyncio.client import connect

        origin = "http://127.0.0.1:8766"

        async def initial(peer):
            await peer.send_json({"count": 0})

        async def inbound(peer, message):
            await peer.send(message)

        async with WebSocketServer(0, origins=[origin], on_connect=initial, on_message=inbound) as server:
            uri = f"ws://127.0.0.1:{server.bound_port}"
            async with connect(uri, origin=origin) as one, connect(uri, origin=origin) as two:
                self.assertEqual(json.loads(await one.recv()), {"count": 0})
                self.assertEqual(json.loads(await two.recv()), {"count": 0})
                await one.send(b"ping")
                self.assertEqual(await one.recv(), b"ping")
                self.assertEqual(await server.broadcast_json(["更新", 2]), 2)
                self.assertEqual(json.loads(await one.recv()), ["更新", 2])
                self.assertEqual(json.loads(await two.recv()), ["更新", 2])
                await two.close()
                async with asyncio.timeout(2):
                    while server.client_count != 1:
                        await asyncio.sleep(0.001)
                self.assertEqual(await server.broadcast("remaining"), 1)
                self.assertEqual(await one.recv(), "remaining")
        self.assertIsNone(server.bound_port)
        self.assertEqual(server.client_count, 0)

    async def test_default_rejects_an_unlisted_browser_origin(self):
        from websockets.asyncio.client import connect
        from websockets.exceptions import InvalidStatus

        async with WebSocketServer(0) as server:
            uri = f"ws://127.0.0.1:{server.bound_port}"
            with patch.object(logging.getLogger("websockets.server"), "disabled", True):
                with self.assertRaises(InvalidStatus) as caught:
                    await connect(uri, origin="https://another.example")
            self.assertEqual(caught.exception.response.status_code, 403)
            async with connect(uri):
                self.assertEqual(server.client_count, 1)

    async def test_occupied_port_and_restart_with_open_client(self):
        from websockets.asyncio.client import connect

        server = WebSocketServer(0)
        async with server:
            with self.assertRaises(OSError):
                await WebSocketServer(server.bound_port).start()
            client = await connect(f"ws://127.0.0.1:{server.bound_port}")
            self.addAsyncCleanup(client.close)
        await asyncio.wait_for(client.wait_closed(), timeout=2)
        async with server:
            self.assertGreater(server.bound_port, 0)
