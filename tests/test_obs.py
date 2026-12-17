import asyncio
import base64
import hashlib
from importlib.util import find_spec
import json
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from stream_helper_core.obs import OBSClient, OBSConnectionError


class OBSClientTests(unittest.TestCase):
    def test_common_requests_and_clean_shutdown(self):
        client = Mock()
        client.get_scene_list.return_value = SimpleNamespace(scenes=[{"sceneName": "Game"}])
        client.get_scene_item_id.return_value = SimpleNamespace(scene_item_id=12)
        factory = Mock(return_value=client)
        with OBSClient(password="private", client_factory=factory) as obs:
            self.assertTrue(obs.is_connected)
            self.assertEqual(obs.list_scenes(), [{"sceneName": "Game"}])
            self.assertEqual(obs.get_scene_item_id("Game", "Counter"), 12)
            obs.set_scene("Game")
            obs.set_scene_item_enabled("Game", 12, True)
            obs.set_text("Label", "123")
            obs.request("GetVersion")
        factory.assert_called_once_with(host="127.0.0.1", port=4455, password="private", timeout=5)
        client.get_version.assert_called_once_with()
        client.set_current_program_scene.assert_called_once_with("Game")
        client.set_scene_item_enabled.assert_called_once_with("Game", 12, True)
        client.set_input_settings.assert_called_once_with("Label", {"text": "123"}, True)
        client.send.assert_called_once_with("GetVersion", None, raw=True)
        client.disconnect.assert_called_once_with()
        self.assertFalse(obs.is_connected)

    def test_transport_failure_does_not_resend_a_mutation(self):
        failed = Mock()
        failed.set_current_program_scene.side_effect = BrokenPipeError("closed")
        healthy = Mock()
        factory = Mock(side_effect=[failed, healthy])
        obs = OBSClient(client_factory=factory)
        self.addCleanup(obs.disconnect)
        obs.connect()
        with self.assertRaises(OBSConnectionError):
            obs.set_scene("Game")
        failed.set_current_program_scene.assert_called_once_with("Game")
        failed.disconnect.assert_called_once_with()
        self.assertFalse(obs.is_connected)
        with self.assertRaises(OBSConnectionError):
            obs.list_scenes()
        self.assertEqual(factory.call_count, 1)
        obs.reconnect()
        self.assertTrue(obs.is_connected)
        healthy.set_current_program_scene.assert_not_called()

    def test_connect_probe_failure_closes_partial_connection(self):
        backend = Mock()
        backend.get_version.side_effect = RuntimeError("OBS returned an error")
        obs = OBSClient(client_factory=Mock(return_value=backend))
        with self.assertRaises(OBSConnectionError):
            obs.connect()
        backend.disconnect.assert_called_once_with()
        self.assertFalse(obs.is_connected)

    def test_a_rejected_request_does_not_drop_the_connection(self):
        backend = Mock()
        backend.get_scene_list.side_effect = ValueError("not available")
        with OBSClient(client_factory=Mock(return_value=backend)) as obs:
            with self.assertRaises(ValueError):
                obs.list_scenes()
            self.assertTrue(obs.is_connected)


@unittest.skipUnless(find_spec("obsws_python") and find_spec("websockets"), "requires OBS and WebSocket extras")
class OBSProtocolTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_obs_backend_with_an_authenticated_protocol_stub(self):
        from websockets.asyncio.server import serve

        password = "obs-test-secret"
        operations = []

        async def handler(peer):
            await peer.send(json.dumps({
                "op": 0, "d": {"obsWebSocketVersion": "5.5.0", "rpcVersion": 1,
                              "authentication": {"salt": "salt", "challenge": "challenge"}},
            }))
            identify = json.loads(await peer.recv())
            secret = base64.b64encode(hashlib.sha256((password + "salt").encode()).digest())
            expected = base64.b64encode(hashlib.sha256(secret + b"challenge").digest()).decode()
            self.assertEqual(identify["d"]["authentication"], expected)
            await peer.send(json.dumps({"op": 2, "d": {"negotiatedRpcVersion": 1}}))
            async for message in peer:
                request = json.loads(message)["d"]
                operations.append(request)
                response = {"op": 7, "d": {
                    "requestType": request["requestType"], "requestId": request["requestId"],
                    "requestStatus": {"result": True, "code": 100},
                    "responseData": {"obsVersion": "31.0.0"},
                }}
                await peer.send(json.dumps(response))

        async with serve(handler, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]

            def use_obs():
                with OBSClient(port=port, password=password) as obs:
                    obs.set_scene("Game")

            with self.assertLogs("obsws_python", level="INFO") as captured:
                await asyncio.to_thread(use_obs)
        self.assertNotIn(password, "\n".join(captured.output))
        self.assertEqual([x["requestType"] for x in operations], ["GetVersion", "SetCurrentProgramScene"])
        self.assertEqual(operations[-1]["requestData"], {"sceneName": "Game"})
