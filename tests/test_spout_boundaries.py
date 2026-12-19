import ctypes
import threading
import unittest
from contextlib import contextmanager
from unittest.mock import Mock, patch

from stream_helper_core.spout import SpoutReceiver, _NativeSession


class SpoutBoundaryTests(unittest.TestCase):
    def test_old_frame_is_invalidated_on_resize(self):
        native = Mock()
        native.isConnected.return_value = True
        native.receiveTexture.return_value = True
        native.isUpdated.return_value = False
        native.isFrameNew.return_value = True
        native.getSenderWidth.side_effect = [1920, 1920, 1280]
        native.getSenderHeight.side_effect = [1080, 1080, 720]
        texture = Mock(id=ctypes.c_uint(42))
        old = object()
        texture.read_rgb.return_value = old
        rx = SpoutReceiver("OBS")
        frames = []

        def after_poll(*_):
            frames.append(rx.latest_frame)
            if len(frames) == 3:
                rx._stop.set()

        native.waitFrameSync.side_effect = after_poll
        rx._receive(_NativeSession(native, texture, "OBS"))
        self.assertIs(frames[1], old)
        self.assertIsNone(frames[2])

    def test_stop_during_poll_suppresses_late_delivery(self):
        entered, release = threading.Event(), threading.Event()
        seen, closed = [], []

        def poll(*args, **kwargs):
            entered.set()
            if not release.wait(3):
                raise TimeoutError("test release missing")
            return True, True, object()

        class Backend:
            @contextmanager
            def open(self, name):
                yield Mock(poll=poll)

            def close(self):
                closed.append(threading.get_ident())

        with patch("stream_helper_core.spout._QtBackend", Backend):
            rx = SpoutReceiver("OBS", on_frame=seen.append)
            rx.start()
            try:
                self.assertTrue(entered.wait(2))
                self.assertFalse(rx.stop(timeout=0))
                self.assertFalse(closed)
                with self.assertRaises(RuntimeError):
                    rx.start()
            finally:
                release.set()
                self.assertTrue(rx.stop(timeout=2))
            self.assertEqual(closed, [threading.get_ident()])
            self.assertIsNone(rx.latest_frame)
            self.assertEqual(seen, [])
