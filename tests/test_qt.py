"""Use the real Qt event loop and Python worker threads, without a display."""

from importlib.util import find_spec
from threading import Event, Thread, get_ident
import unittest

if find_spec("PySide6") is not None:
    from PySide6.QtCore import QCoreApplication, QEventLoop, QTimer
    from stream_helper_core.qt import QtRelay, QtShutdownPoll


@unittest.skipUnless(find_spec("PySide6"), "qt extra is not installed")
class QtAdapterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QCoreApplication.instance() or QCoreApplication([])

    def until(self, observed, timeout_ms=1000):
        loop = QEventLoop()
        check = QTimer()
        check.setInterval(1)
        check.timeout.connect(lambda: loop.quit() if observed() else None)
        deadline = QTimer()
        deadline.setSingleShot(True)
        deadline.timeout.connect(loop.quit)
        check.start()
        deadline.start(timeout_ms)
        loop.exec()
        self.assertTrue(observed(), "Qt event loop timed out")

    def test_ordered_posts_run_on_gui_thread_and_yield_between_batches(self):
        seen = []
        ids = []
        relay = QtRelay()
        self.addCleanup(relay.close)
        relay.received.connect(lambda value: (seen.append(value), ids.append(get_ident())))
        worker_id = []

        def send():
            worker_id.append(get_ident())
            for n in range(100):
                relay.post(n)

        worker = Thread(target=send)
        worker.start()
        worker.join(timeout=1)
        self.assertFalse(worker.is_alive())
        self.assertEqual(seen, [])
        self.until(lambda: len(seen) == 100)
        self.assertEqual(seen, list(range(100)))
        self.assertEqual(set(ids), {get_ident()})
        self.assertNotEqual(worker_id[0], get_ident())

    def test_latest_frames_are_coalesced_but_keep_the_latest_payload(self):
        relay = QtRelay(latest=True)
        self.addCleanup(relay.close)
        seen = []
        relay.received.connect(seen.append)
        for n in range(300):
            relay.post(n)
        self.until(lambda: seen)
        self.assertEqual(seen, [299])
        relay.post(300)
        self.until(lambda: len(seen) == 2)
        self.assertEqual(seen, [299, 300])

    def test_close_releases_pending_values_and_rejects_late_worker_results(self):
        relay = QtRelay()
        seen = []
        relay.received.connect(seen.append)
        relay.post("pending")
        relay.close()
        self.assertFalse(relay.post("late"))
        self.app.processEvents()
        self.assertEqual(seen, [])

    def test_shutdown_wait_leaves_event_loop_available_to_other_gui_work(self):
        ready = Event()
        handled = []
        finished = []
        attempts = []
        poll = QtShutdownPoll(
            lambda: (attempts.append(get_ident()), ready.is_set())[1], interval_ms=2,
        )
        self.addCleanup(poll.stop)
        poll.finished.connect(lambda: finished.append(get_ident()))

        def other_event():
            handled.append(True)
            ready.set()

        poll.start()
        self.assertEqual(finished, [])
        QTimer.singleShot(15, other_event)
        self.until(lambda: finished)
        self.assertEqual(handled, [True])
        self.assertGreater(len(attempts), 1)
        self.assertEqual(set(attempts), {get_ident()})
        self.assertEqual(finished, [get_ident()])

    def test_shutdown_reports_a_failed_check_once_and_cancels_further_checks(self):
        errors = []
        calls = []

        def invalid():
            calls.append(True)
            raise RuntimeError("couldn't stop")

        poll = QtShutdownPoll(invalid, interval_ms=2)
        self.addCleanup(poll.stop)
        poll.failed.connect(errors.append)
        poll.start()
        self.app.processEvents()
        self.assertEqual(calls, [True])
        self.assertRegex(str(errors[0]), "couldn't stop")
