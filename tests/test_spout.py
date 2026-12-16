from contextlib import contextmanager
import ctypes
from importlib.util import find_spec
import sys
import threading
from unittest.mock import Mock, patch
import unittest

from stream_helper_core.spout import (
    SpoutReceiver, SpoutUnavailableError, _NativeSession, _Texture,
)


class SpoutTests(unittest.TestCase):
    @unittest.skipIf(sys.platform == "win32", "platform-preflight test runs on non-Windows")
    def test_non_windows_reports_unsupported_when_used(self):
        with self.assertRaisesRegex(SpoutUnavailableError, "Windows x64"):
            SpoutReceiver("OBS").start()

    def test_native_session_handles_resize_and_missing_frame_new_flag(self):
        native = Mock()
        native.isConnected.return_value = True
        native.receiveTexture.return_value = True
        native.isUpdated.side_effect = [True, False, False, True, False]
        native.isFrameNew.return_value = False
        native.getSenderWidth.side_effect = [1920, 1920, 1920, 1280, 1280]
        native.getSenderHeight.side_effect = [1080, 1080, 1080, 720, 720]
        texture = Mock(id=ctypes.c_uint(42), read_rgb=Mock(return_value="frame"))
        session = _NativeSession(native, texture, "OBS")
        self.assertEqual(session.poll(True), (True, True, None))  # First resize.
        self.assertEqual(session.poll(False), (True, True, None))  # No new frame.
        self.assertEqual(session.poll(True), (True, True, "frame"))  # Periodic fallback.
        self.assertEqual(session.poll(True), (True, True, None))  # Changed resolution.
        self.assertEqual(session.poll(True), (True, True, "frame"))
        self.assertEqual([x.args for x in texture.resize.call_args_list], [(1920, 1080), (1280, 720)])
        session.wait()
        native.waitFrameSync.assert_called_once_with("OBS", 16)

    def test_worker_recovers_and_delivers_raw_frame_before_stop(self):
        given = object()
        seen = threading.Event()
        received = []
        native_retries = []
        closed = threading.Event()

        first, second = Mock(), Mock()
        first.poll.side_effect = [
            (True, True, "before-loss"),
            RuntimeError("temporary GPU error"),
        ]
        second.poll.return_value = (True, True, given)

        class FakeBackend:
            @contextmanager
            def open(self, sender_name):
                native_retries.append(sender_name)
                yield first if len(native_retries) == 1 else second

            def close(self):
                closed.set()

        def callback(frame):
            received.append(frame)
            if frame is given:
                seen.set()

        with patch("stream_helper_core.spout._QtBackend", FakeBackend):
            receiver = SpoutReceiver("OBS", on_frame=callback, retry_interval=0.01)
            self.addCleanup(receiver.stop)
            self.assertTrue(receiver.start())
            self.assertFalse(receiver.start())
            self.assertTrue(seen.wait(2))
            self.assertIs(receiver.latest_frame, given)
            self.assertTrue(receiver.status.connected)
            self.assertIsNone(receiver.status.error)
            self.assertTrue(receiver.stop())
        self.assertEqual(native_retries, ["OBS", "OBS"])
        self.assertEqual(received[0], "before-loss")
        self.assertTrue(closed.is_set())
        self.assertIsNone(receiver.latest_frame)

    def test_disconnect_discards_frame_and_exposes_available_senders(self):
        given = object()
        native = Mock()
        native.poll.side_effect = [
            (True, True, given), (False, False, None), (False, False, None),
        ]
        native.senders.return_value = ("Another sender",)
        receiver = SpoutReceiver("OBS")

        def finish(_seconds):
            receiver._stop.set()
            return True

        with patch.object(receiver._stop, "wait", side_effect=finish):
            receiver._receive(native)
        self.assertIsNone(receiver.latest_frame)
        self.assertFalse(receiver.status.connected)
        self.assertEqual(receiver.status.senders, ("Another sender",))

    @unittest.skipUnless(find_spec("numpy"), "optional NumPy needed to test native RGB buffers")
    def test_opengl_frame_is_immutable_and_independent_of_reused_buffer(self):
        import numpy as np

        gl = Mock()
        gl.glGenTextures.side_effect = lambda count, ident: setattr(ident._obj, "value", 42)
        pixel = [1, 2, 3, 4, 255, 128, 0, 1]

        def to_buffer(*args):
            ctypes.memmove(args[-1], bytes(pixel), len(pixel))

        gl.glGetTexImage.side_effect = to_buffer
        with _Texture(gl, np) as texture:
            texture.resize(2, 1)
            frame = texture.read_rgb()
            pixel[:] = [9] * 8
            second_frame = texture.read_rgb()
        self.assertEqual(frame.tolist(), [[[1, 2, 3], [255, 128, 0]]])
        self.assertEqual(second_frame.tolist(), [[[9, 9, 9], [9, 9, 9]]])
        self.assertFalse(frame.flags.writeable)
        gl.glDeleteTextures.assert_called_once()
