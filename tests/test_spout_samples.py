import ctypes
from importlib.util import find_spec
import unittest
from unittest.mock import Mock, patch

from stream_helper_core.spout import SpoutReceiver, _NativeSession, _Texture


class SampleTests(unittest.TestCase):
    def run_clock(self, updates=(), invalid=(), disconnect=(), failures=(), interval=.05):
        native = Mock()
        texture = Mock(id=ctypes.c_uint(1))
        session = _NativeSession(native, texture, "source")
        samples, snapshots = [], []
        rx = SpoutReceiver("source", on_sample=samples.append, read_interval=interval)
        ticks = iter([-1, 0, 10, 20, 50, 60, 150])
        tick = next(ticks)

        def advance(*args):
            nonlocal tick
            snapshots.append(rx.latest_sample)
            tick = next(ticks, None)
            if tick is None:
                rx._stop.set()

        native.isConnected.side_effect = lambda: tick not in disconnect
        native.getSenderList.return_value = []
        native.receiveTexture.side_effect = lambda *_: tick not in failures
        native.getSenderWidth.side_effect = lambda: int(tick not in invalid)
        native.getSenderHeight.return_value = 1
        native.isUpdated.side_effect = lambda: tick in updates
        native.isFrameNew.side_effect = lambda: tick in (0, 10)
        texture.read_rgb.side_effect = lambda: tick
        native.waitFrameSync.side_effect = advance
        with patch.object(rx._stop, "wait", advance), patch(
            "stream_helper_core.spout.time.monotonic", side_effect=lambda: tick / 1000
        ), patch("stream_helper_core.spout.time.monotonic_ns", lambda: tick * 10**6):
            rx._receive(session)
        self.assertIs(samples[-1], rx.latest_sample)
        self.assertEqual(samples[-1].rgb, rx.latest_frame)
        return samples, snapshots

    def test_pending_and_fallback(self):
        samples, snapshots = self.run_clock()
        self.assertEqual([(s.rgb, s.fallback) for s in samples],
                         [(0, False), (50, False), (150, True)])
        self.assertIs(snapshots[1], snapshots[3])
        self.assertEqual([s.sequence for s in samples], [1, 2, 3])
        self.assertEqual([s.rgb for s in self.run_clock(failures=[50])[0]], [0, 60])
        self.assertEqual([s.rgb for s in self.run_clock(interval=.2)[0]], [0])
        self.assertEqual([s.rgb for s in self.run_clock(interval=0)[0]], [0, 10, 150])

    def test_generation_resets_pending(self):
        for case in (dict(updates=[20]), dict(invalid=[20, 50]), dict(disconnect=[20])):
            samples, snapshots = self.run_clock(**case)
            self.assertIsNone(snapshots[3])
            self.assertGreater(samples[1].generation, samples[0].generation)
            self.assertTrue(samples[1].fallback)
            self.assertEqual(samples[1].sequence, 1)

    def test_options(self):
        for value in (-1, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                SpoutReceiver("source", read_interval=value)
        with self.assertRaises(ValueError):
            SpoutReceiver("source", on_frame=print, on_sample=print)

    @unittest.skipUnless(find_spec("numpy"), "requires numpy")
    def test_conversion(self):
        import numpy as np
        texture = _Texture(Mock(), np)
        texture._pixels = np.arange(8, dtype=np.uint8).reshape(1, 2, 4)
        texture.converter = lambda rgba: rgba[..., :3]
        old = texture.read_rgb()
        texture._pixels.fill(0)
        self.assertEqual(old.tolist(), [[[0, 1, 2], [4, 5, 6]]])
        self.assertTrue(old.flags.c_contiguous)
        self.assertFalse(old.flags.writeable)
        owned = old.copy()
        texture.converter = lambda rgba: owned
        self.assertIs(texture.read_rgb(), owned)
        texture.converter = lambda rgba: rgba
        with self.assertRaises(ValueError):
            texture.read_rgb()

    def test_restart_and_callback_failure(self):
        from contextlib import contextmanager
        from threading import Event

        ready = Event()
        seen = []

        class Backend:
            @contextmanager
            def open(self, name):
                session = Mock()
                session.poll.return_value = True, True, object()
                session.wait.side_effect = lambda: rx._stop.wait(.001)
                yield session

            def close(self):
                pass

        def consume(sample):
            seen.append(sample)
            if sample.sequence <= 2:
                raise ValueError("analysis")
            ready.set()

        rx = SpoutReceiver("source", on_sample=consume)
        with patch("stream_helper_core.spout._QtBackend", Backend), self.assertLogs(
            "stream_helper_core.spout", "ERROR"
        ) as logs:
            for _ in range(2):
                ready.clear()
                rx.start()
                try:
                    self.assertTrue(ready.wait(2))
                finally:
                    self.assertTrue(rx.stop())
                self.assertIsNone(rx.latest_sample)
        self.assertEqual(len(logs.records), 2)
        self.assertGreater(seen[-1].generation, seen[0].generation)
        self.assertGreater(seen[-1].completed_ns, seen[0].completed_ns)

    def test_failed_new_flag_and_pending_success(self):
        for interval in (0, .05):
            for failures, expected in (
                ([10], [(0, False), (150, True)]),
                ([50], [(0, False), (60, False)] if interval else
                 [(0, False), (10, False), (150, True)]),
            ):
                with self.subTest(interval=interval, failures=failures):
                    samples, _ = self.run_clock(interval=interval, failures=failures)
                    self.assertEqual([(s.rgb, s.fallback) for s in samples], expected)
                    self.assertEqual([s.sequence for s in samples],
                                     list(range(1, len(expected) + 1)))
