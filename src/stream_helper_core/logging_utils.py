"""Share one rotating handler per resolved log path in a process."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
from threading import RLock
from weakref import ref, WeakSet, WeakValueDictionary

_lock = RLock()
_handlers: WeakValueDictionary[str, _SharedHandler] = WeakValueDictionary()


class _SharedHandler(RotatingFileHandler):
    def __init__(self, path, key, *, max_bytes, backup_count, encoding, formatter):
        self._key = key
        self._loggers: WeakSet[logging.Logger] = WeakSet()
        self._last_record: ref[logging.LogRecord] | None = None
        self._overlapping_records: WeakValueDictionary[int, logging.LogRecord] = WeakValueDictionary()
        self._settings = (max_bytes, backup_count, encoding, formatter)
        super().__init__(path, maxBytes=max_bytes, backupCount=backup_count, encoding=encoding)
        self.setFormatter(formatter)

    def emit(self, record):
        if self._closed:
            return
        # If this handler is attached to both the child and an ancestor,
        # propagation can otherwise send the same record to this file twice.
        # Handler.handle() holds this handler's lock during emit. Keep
        # identity tracking per file, off the record and only while it lives.
        # Most writes can use only the latest weak reference. Preserve older
        # live records separately if other threads or handlers interleave.
        last = self._last_record
        previous = last() if last is not None else None
        if previous is record:
            return
        overlapping = self._overlapping_records
        if overlapping and overlapping.get(id(record)) is record:
            return
        if previous is not None:
            overlapping[id(previous)] = previous
        self._last_record = ref(record)
        super().emit(record)

    def close(self):
        # Match logging.shutdown()'s handler-first lock order. Attach never
        # takes a handler lock; no second open can race with closing the file.
        with self.lock, _lock:
            try:
                super().close()
            finally:
                for logger in list(self._loggers):
                    logger.removeHandler(self)
                self._loggers.clear()
                self._last_record = None
                self._overlapping_records.clear()
                if _handlers.get(self._key) is self:
                    del _handlers[self._key]


def attach_rotating_file_handler(
    logger: logging.Logger,
    path: str | os.PathLike[str],
    *,
    max_bytes: int,
    backup_count: int,
    encoding: str = "utf-8",
    formatter: logging.Formatter | None = None,
) -> RotatingFileHandler:
    """Attach and return a process-shared handler, without changing logger policy.

    Create the parent directory at the call site. All callers for the same
    resolved path must use the same rotation settings and formatter instance.
    Closing the returned handler detaches it from all loggers attached here.
    """
    target = Path(path).resolve()
    key = os.path.normcase(target)
    with _lock:
        handler = _handlers.get(key)
        if handler is None:
            handler = _SharedHandler(
                target, key, max_bytes=max_bytes, backup_count=backup_count,
                encoding=encoding, formatter=formatter,
            )
            _handlers[key] = handler
        elif handler._settings != (max_bytes, backup_count, encoding, formatter):
            raise ValueError("A rotating handler already has different settings for this path")
        handler._loggers.add(logger)
        logger.addHandler(handler)  # stdlib already makes repeated registration idempotent
        return handler
