import ctypes
import unittest
from unittest.mock import Mock, patch

from stream_helper_core.spout import SpoutReceiver, _NativeSession


class PacingTests(unittest.TestCase):
    def capture(self, timeline, *, conversion=0, unlimited_at=None):
        """Each row specifies poll start, receive completion (ms), and new flag."""
        native = Mock()
        native.isConnected.return_value = True
        native.isUpdated.return_value = False
        native.getSenderWidth.return_value = native.getSenderHeight.return_value = 1
        texture = Mock(id=ctypes.c_uint(1))
        samples = []
        rx = SpoutReceiver("test", read_interval=.05, on_sample=samples.append)
        rows = iter(timeline)
        now = -1  # allocation
        end = -1
        native.isFrameNew.return_value = False

        def receive(*args):
            nonlocal now
            now = end
            return True

        def read():
            nonlocal now
            start = now
            now += conversion
            return start

        def advance(*args):
            nonlocal now, end
            row = next(rows, None)
            if row is None:
                rx._stop.set()
                return
            now, end, native.isFrameNew.return_value = row
            if now == unlimited_at:
                rx.read_interval = 0

        native.receiveTexture.side_effect = receive
        native.waitFrameSync.side_effect = advance
        texture.read_rgb.side_effect = read
        with patch("stream_helper_core.spout.time.monotonic", lambda: now / 1000), \
             patch("stream_helper_core.spout.time.monotonic_ns", lambda: now * 10**6), \
             patch("stream_helper_core.spout.time.perf_counter_ns", lambda: now * 10**6):
            rx._receive(_NativeSession(native, texture, "test"))
        self.assertEqual(native.receiveTexture.call_count, len(timeline) + 1)
        return samples

    def test_long_receive_does_not_shorten_next_interval(self):
        samples = self.capture([(0, 80, True), (81, 81, True), (130, 130, False)])
        self.assertEqual([s.rgb for s in samples], [80, 130])
        self.assertFalse(samples[-1].fallback)

    def test_deadline_crossed_in_receive(self):
        samples = self.capture([(0, 0, True), (40, 55, True)])
        self.assertEqual([s.rgb for s in samples], [0, 55])

    def test_conversion_time_counts_towards_interval(self):
        samples = self.capture([(0, 0, True), (81, 81, True)], conversion=80)
        self.assertEqual([s.rgb for s in samples], [0, 81])
        self.assertEqual([s.completed_ns for s in samples], [80_000_000, 161_000_000])

    def test_fallback_from_actual_read_start(self):
        samples = self.capture([(0, 80, True), (179, 179, False), (180, 180, False)])
        self.assertEqual([(s.rgb, s.fallback) for s in samples], [(80, False), (180, True)])

    def test_switch_to_unlimited(self):
        samples = self.capture([(0, 0, True), (10, 10, True), (20, 20, False),
                                (21, 21, True)], unlimited_at=20)
        self.assertEqual([s.rgb for s in samples], [0, 20, 21])
