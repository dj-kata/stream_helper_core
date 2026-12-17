"""Qt adapters for worker results and cooperative shutdown."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from threading import Lock

try:
    from PySide6.QtCore import QObject, QThread, QTimer, Qt, Signal, Slot
except ImportError as exc:
    raise ImportError("Install stream-helper-core[qt] to use its Qt adapters.") from exc


class QtRelay(QObject):
    """Deliver worker messages on this object's Qt thread.

    Create on the GUI thread and call close() before deleting its parent.
    The default preserves FIFO order; latest=True replaces pending values
    (useful for preview frames, not input events). Payloads aren't copied.
    """

    received = Signal(object)
    _wake = Signal()

    def __init__(self, parent: QObject | None = None, *, latest: bool = False):
        super().__init__(parent)
        self._lock = Lock()
        self._queue: deque[object] = deque(maxlen=1 if latest else None)
        self._closed = False
        self._scheduled = False
        self._wake.connect(self._deliver, Qt.ConnectionType.QueuedConnection)

    def post(self, value: object) -> bool:
        """Accept a value from any thread, or return False after close()."""
        with self._lock:
            if self._closed:
                return False
            self._queue.append(value)
            if not self._scheduled:
                self._scheduled = True
                self._wake.emit()
        return True

    def close(self) -> None:
        """Stop accepting messages and release pending values."""
        with self._lock:
            self._closed = True
            self._queue.clear()

    @Slot()
    def _deliver(self) -> None:
        # Yield to other GUI events when many ordered messages arrive together.
        for _ in range(32):
            with self._lock:
                if not self._queue:
                    self._scheduled = False
                    return
                value = self._queue.popleft()
            self.received.emit(value)
        with self._lock:
            if self._queue:
                self._wake.emit()
            else:
                self._scheduled = False


class QtShutdownPoll(QObject):
    """Poll a nonblocking app-owned shutdown check without joining workers.

    Request cancellation on the threads or resources first. Then start() on
    this object's Qt thread. check() may perform a short nonblocking cleanup
    step and returns True when the app can finish. No thread is terminated.
    """

    finished = Signal()
    failed = Signal(object)

    def __init__(
        self, check: Callable[[], bool], parent: QObject | None = None, *, interval_ms: int = 100,
    ):
        super().__init__(parent)
        if interval_ms < 1:
            raise ValueError("interval_ms must be positive")
        self._check = check
        self._timer = QTimer(self)
        self._timer.setInterval(interval_ms)
        self._timer.timeout.connect(self._poll)

    def _check_thread(self) -> None:
        if QThread.currentThread() != self.thread():
            raise RuntimeError("Control QtShutdownPoll from its Qt thread.")

    def start(self) -> None:
        """Check once immediately and retry on the event loop if needed."""
        self._check_thread()
        if not self._timer.isActive():
            self._timer.start()
            self._poll()

    def stop(self) -> None:
        self._check_thread()
        self._timer.stop()

    @Slot()
    def _poll(self) -> None:
        if not self._timer.isActive():
            return
        try:
            complete = self._check()
        except Exception as exc:
            self.stop()
            self.failed.emit(exc)
            return
        if complete:
            self.stop()
            self.finished.emit()
