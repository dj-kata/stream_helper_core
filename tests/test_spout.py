from contextlib import contextmanager
import ctypes
from importlib.util import find_spec
import sys
import threading
from unittest.mock import Mock, patch
import unittest

from stream_helper_core.spout import (
    SpoutReceiver, SpoutUnavailableError, _NativeSession, _QtBackend, _Texture,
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

    def test_timeout_preserves_diagnostics_for_missing_texture_or_invalid_size(self):
        for dimensions, result in (((1, 1), False), ((0, 1), True)):
            with self.subTest(dimensions=dimensions):
                width, height = dimensions
                native = Mock()
                native.isConnected.return_value = True
                native.receiveTexture.return_value = result
                native.isUpdated.return_value = False
                native.isFrameNew.return_value = False
                native.getSenderWidth.return_value = width
                native.getSenderHeight.return_value = height
                texture = Mock(id=ctypes.c_uint(42))
                session = _NativeSession(native, texture, "OBS")
                clock = iter((0.0, 0.0, 6.0))
                with patch("stream_helper_core.spout.time.monotonic", side_effect=lambda: next(clock)):
                    with self.assertRaisesRegex(
                        TimeoutError, f"receiveTexture={result}, isFrameNew=False, isUpdated=False, size={width}x{height}",
                    ):
                        SpoutReceiver("OBS")._receive(session)

    def test_idle_sender_is_not_timed_out_and_frame_new_is_optional(self):
        native = Mock()
        raw_frame = object()
        native.poll.side_effect = [
            (False, False, None),
            (False, False, None),
            (True, True, raw_frame),
            (True, True, raw_frame),
        ]
        native.senders.return_value = ("Other sender",)
        seen = []
        receiver = None

        def frame_callback(frame):
            seen.append(frame)
            if len(seen) == 2:
                receiver._stop.set()

        receiver = SpoutReceiver("OBS", on_frame=frame_callback)
        clock = iter((0.0, 0.0, 10.0, 20.0, 30.0))
        with patch("stream_helper_core.spout.time.monotonic", side_effect=lambda: next(clock)):
            receiver._receive(native)
        self.assertEqual(seen, [raw_frame, raw_frame])
        self.assertTrue(receiver.status.connected)

    def test_stop_interrupts_native_retry_without_opening_another_session(self):
        attempt = threading.Event()
        closed = threading.Event()

        class FakeBackend:
            @contextmanager
            def open(self, _name):
                attempt.set()
                raise RuntimeError("context unavailable")
                yield

            def close(self):
                closed.set()

        with patch("stream_helper_core.spout._QtBackend", FakeBackend):
            receiver = SpoutReceiver("OBS", retry_interval=60)
            self.addCleanup(receiver.stop)
            receiver.start()
            self.assertTrue(attempt.wait(2))
            self.assertTrue(receiver.stop(timeout=1))
            self.assertTrue(closed.is_set())
            self.assertIsNone(receiver.status.error)

    @unittest.skipUnless(find_spec("numpy"), "optional NumPy needed to test native RGB buffers")
    def test_native_context_cleanup_after_receive_failure(self):
        import numpy as np

        backend = _QtBackend.__new__(_QtBackend)
        backend._numpy = np
        qt = Mock()
        backend._context_class = Mock(return_value=qt)
        backend._surface = Mock()
        receiver = Mock()
        receiver.receiveTexture.side_effect = RuntimeError("capture failed")
        context_manager = Mock()
        context_manager.__enter__ = Mock(return_value=receiver)
        context_manager.__exit__ = Mock(return_value=False)
        backend._spout = Mock(SpoutReceiver=Mock(return_value=context_manager))
        gl = Mock()
        gl.glGenTextures.side_effect = lambda _count, ident: setattr(ident._obj, "value", 42)

        with patch("stream_helper_core.spout.ctypes.WinDLL", create=True, return_value=gl):
            with self.assertRaisesRegex(RuntimeError, "capture failed"):
                with backend.open("OBS") as session:
                    session.poll(True)
        receiver.setReceiverName.assert_called_once_with("OBS")
        context_manager.__exit__.assert_called_once()
        gl.glDeleteTextures.assert_called_once()
        qt.doneCurrent.assert_called_once()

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
