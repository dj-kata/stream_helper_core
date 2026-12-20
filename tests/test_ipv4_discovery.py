"""IPv4 worker lifecycle tests without real NICs."""

from threading import Event, Thread
from unittest import TestCase
from unittest.mock import Mock, patch

from stream_helper_core import network_info as net


LAN1 = net.NetworkInterface("LAN", "10.0.0.1")
LAN2 = net.NetworkInterface("LAN", "10.0.0.2")


class IPv4DiscoveryTests(TestCase):
    def setUp(self):
        self.now = 0.0
        self.workers = []
        self.start_result = None
        override = patch.object(net, "Thread", side_effect=self.make_worker)
        override.start()
        self.addCleanup(override.stop)

    def make_worker(self, **kwargs):
        worker = Thread(**kwargs)
        if self.start_result is not None:
            worker.start = self.start_result
        self.workers.append(worker)
        return worker

    def discovery(self, provider, **kwargs):
        discovery = net.IPv4Discovery(clock=lambda: self.now, enumerate_interfaces=provider, **kwargs)
        self.addCleanup(discovery.close)
        return discovery

    def finish_last(self):
        worker = self.workers[-1]
        worker.join(2)
        self.assertFalse(worker.is_alive())

    def test_interval_and_disabled_cadence(self):
        for enabled, expected in ((True, 12), (False, 0)):
            with self.subTest(enabled=enabled):
                self.workers.clear()
                lookup = Mock(return_value=[LAN1])
                discovery = self.discovery(lookup)
                for tick in range(120):
                    self.now = tick * 0.5
                    discovery.poll(enabled)
                    if self.workers:
                        self.finish_last()
                self.assertEqual(lookup.call_count, expected)
                self.assertEqual(discovery.poll(enabled), (LAN1,) if enabled else ())

    def test_cache_identity_changes_only_with_contents(self):
        discovery = self.discovery(Mock(side_effect=[[LAN1], [LAN1], [LAN2]]))
        self.assertEqual(discovery.poll(), ())
        self.finish_last()
        first = discovery.poll()
        self.assertEqual(first, (LAN1,))
        self.now = 5
        self.assertIs(discovery.poll(), first)
        self.finish_last()
        self.assertIs(discovery.poll(), first)
        self.now = 10
        self.assertIs(discovery.poll(), first)
        self.finish_last()
        self.assertEqual(discovery.poll(), (LAN2,))

    def test_setting_change_waits_for_old_worker_then_restarts(self):
        self._check_stale_result(disable=False)

    def test_disabled_result_is_discarded_even_after_reenable(self):
        self._check_stale_result(disable=True)

    def _check_stale_result(self, *, disable):
        entered, release = Event(), Event()

        def slow_lookup():
            entered.set()
            release.wait(3)
            return [LAN1]

        lookup = Mock()
        lookup.side_effect = lambda: slow_lookup() if lookup.call_count == 1 else [LAN2]
        discovery = self.discovery(lookup)
        try:
            self.assertEqual(discovery.poll(), ())
            self.assertTrue(entered.wait(2))
            self.now = 20
            if disable:
                self.assertEqual(discovery.poll(False), ())
            else:
                self.assertEqual(discovery.poll(refresh=True), ())
            self.assertEqual(discovery.poll(), ())
            self.assertEqual(len(self.workers), 1)
        finally:
            release.set()
            self.finish_last()

        self.assertEqual(discovery.poll(), ())
        self.finish_last()
        self.assertEqual(discovery.poll(), (LAN2,))
        self.assertEqual(lookup.call_count, 2)

    def test_empty_error_and_recovery(self):
        lookup = Mock(side_effect=[[LAN1], RuntimeError, [], [LAN2]])
        discovery = self.discovery(lookup)
        for index, expected in enumerate(((LAN1,), (), (), (LAN2,))):
            self.now = 5 * index
            discovery.poll()
            self.finish_last()
            self.assertEqual(discovery.poll(), expected)

    def test_worker_start_failure_retries_on_schedule_and_clears_stale_result(self):
        lookup = Mock(return_value=[LAN1])
        discovery = self.discovery(lookup)
        discovery.poll()
        self.finish_last()
        self.assertEqual(discovery.poll(), (LAN1,))
        self.start_result = Mock(side_effect=RuntimeError)
        self.now = 5
        self.assertEqual(discovery.poll(), ())
        self.now = 9
        self.assertEqual(discovery.poll(), ())
        self.start_result.assert_called_once_with()
        self.start_result = None
        self.now = 10
        discovery.poll()
        self.finish_last()
        self.assertEqual(discovery.poll(), (LAN1,))
        self.assertEqual(lookup.call_count, 2)

    def test_close_does_not_join_or_restart(self):
        entered, release = Event(), Event()

        def slow_lookup():
            entered.set()
            release.wait(3)
            return [LAN1]

        lookup = Mock(side_effect=slow_lookup)
        discovery = self.discovery(lookup)
        try:
            discovery.poll()
            self.assertTrue(entered.wait(2))
            discovery.close()
            discovery.close()
            self.assertTrue(self.workers[-1].daemon)
            self.assertTrue(self.workers[-1].is_alive())
            self.assertEqual(discovery.poll(refresh=True), ())
        finally:
            release.set()
            self.finish_last()
        self.assertEqual(discovery.poll(), ())
        self.assertEqual(lookup.call_count, 1)

    def test_custom_interval_is_validated(self):
        for invalid in (0, -1, float("nan"), float("inf")):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                net.IPv4Discovery(refresh_interval=invalid)
        lookup = Mock(return_value=[LAN1])
        discovery = self.discovery(lookup, refresh_interval=2)
        discovery.poll()
        self.finish_last()
        self.now = 1.9
        self.assertEqual(discovery.poll(), (LAN1,))
        self.assertEqual(lookup.call_count, 1)
        self.now = 2
        discovery.poll()
        self.finish_last()
        self.assertEqual(lookup.call_count, 2)
