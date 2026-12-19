import gc
from io import StringIO
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
from threading import Barrier
import unittest
from unittest.mock import patch
from weakref import ref

from stream_helper_core import logging_utils


class JsonFormatter(logging.Formatter):
    def format(self, record):
        return json.dumps(vars(record), ensure_ascii=False)


class RotatingHandlerTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "example.log"
        self.manager = logging.Manager(logging.RootLogger(logging.WARNING))
        self.formatter = logging.Formatter("%(message)s")

    def logger(self, name, *, propagate=False):
        logger = self.manager.getLogger(name)
        logger.setLevel(logging.INFO)
        logger.propagate = propagate
        return logger

    def attach(self, logger, path=None, **kwargs):
        settings = dict(max_bytes=64, backup_count=2, formatter=self.formatter)
        settings.update(kwargs)
        handler = logging_utils.attach_rotating_file_handler(
            logger, self.path if path is None else path, **settings,
        )
        self.addCleanup(handler.close)
        return handler

    def test_concurrent_setup_opens_once_uses_one_handler_and_rotates(self):
        original = b"x" * 62
        self.path.write_bytes(original)
        loggers = [self.logger(f"test{i % 2}") for i in range(8)]
        barrier = Barrier(len(loggers))
        opened = logging_utils._SharedHandler._open
        opens = []

        def count_open(handler):
            opens.append(handler)
            return opened(handler)

        def attach(logger):
            barrier.wait(timeout=5)
            return self.attach(logger)

        with patch.object(logging_utils._SharedHandler, "_open", count_open):
            with ThreadPoolExecutor(len(loggers)) as pool:
                handlers = list(pool.map(attach, loggers))
        self.assertEqual(len(opens), 1)
        self.assertTrue(all(handler is handlers[0] for handler in handlers))
        self.assertTrue(all(logger.handlers == [handlers[0]] for logger in loggers))
        loggers[0].info("first")
        loggers[1].info("second")
        self.assertEqual(self.path.with_suffix(".log.1").read_bytes(), original)
        self.assertEqual(self.path.read_text(encoding="utf-8").splitlines(), ["first", "second"])

    def test_propagation_does_not_duplicate_file_output(self):
        child = self.logger("parent.child", propagate=True)
        parent = self.logger("parent")
        first = self.attach(child)
        self.assertIs(first, self.attach(parent))
        console = StringIO()
        console_handler = logging.StreamHandler(console)
        self.addCleanup(console_handler.close)
        parent.addHandler(console_handler)
        child.info("record")
        self.assertEqual(console.getvalue().splitlines(), ["record"])
        self.assertEqual(self.path.read_text(encoding="utf-8").splitlines(), ["record"])

    def test_json_handler_before_and_after_shared_file_handler(self):
        logger = self.logger("json")
        before, after = StringIO(), StringIO()

        def attach_json(stream):
            handler = logging.StreamHandler(stream)
            handler.setFormatter(JsonFormatter())
            logger.addHandler(handler)
            self.addCleanup(handler.close)

        attach_json(before)
        self.attach(logger)
        attach_json(after)
        logger.info("日本語")
        self.assertEqual(self.path.read_text(encoding="utf-8").splitlines(), ["日本語"])
        first, second = json.loads(before.getvalue()), json.loads(after.getvalue())
        self.assertEqual(first["msg"], "日本語")
        self.assertNotIn("_sh_core_log_deliveries", first)
        # Text formatting may set the standard "message" field.
        self.assertEqual(second.pop("message"), "日本語")
        self.assertEqual(second, first)

    def test_shared_handler_can_format_json_and_deduplicates_per_destination(self):
        root = self.logger("output")
        leaf = self.logger("output.child", propagate=True)
        other = self.path.with_name("other.log")
        formatter = JsonFormatter()
        for logger in (root, leaf):
            self.attach(logger, max_bytes=4096, formatter=formatter)
            self.attach(logger, other, max_bytes=4096, formatter=formatter)
        leaf.info("record")
        for path in (self.path, other):
            (line,) = path.read_text(encoding="utf-8").splitlines()
            record = json.loads(line)
            self.assertEqual(record["msg"], "record")
            self.assertNotIn("_sh_core_log_deliveries", record)

    def test_interleaved_live_records_are_each_written_once(self):
        logger = self.logger("interleaved")
        handler = self.attach(logger)
        first = logger.makeRecord(logger.name, logging.INFO, "", 0, "first", (), None)
        second = logger.makeRecord(logger.name, logging.INFO, "", 0, "second", (), None)
        third = logger.makeRecord(logger.name, logging.INFO, "", 0, "third", (), None)
        for record in (first, second, first, third, second, first):
            handler.handle(record)
        self.assertEqual(self.path.read_text(encoding="utf-8").splitlines(), ["first", "second", "third"])

    def test_delivery_tracking_does_not_keep_records_alive(self):
        logger = self.logger("memory")
        handler = self.attach(logger)
        tracked = []
        for _ in range(100):
            record = logger.makeRecord(logger.name, logging.INFO, "", 0, "entry", (), None)
            tracked.append(ref(record))
            handler.handle(record)
        del record
        gc.collect()
        self.assertTrue(all(record_ref() is None for record_ref in tracked))
        self.assertEqual(len(handler._overlapping_records), 0)
        self.assertIsNone(handler._last_record())

    def test_distinct_files_and_unrelated_handlers_are_unchanged(self):
        logger = self.logger("example", propagate=True)
        unrelated = logging.NullHandler()
        logger.addHandler(unrelated)
        root_handlers = self.manager.root.handlers.copy()
        other = self.path.with_name("second.log")
        first = self.attach(logger)
        second = self.attach(logger, other)
        self.assertIsNot(first, second)
        self.assertEqual(logger.handlers, [unrelated, first, second])
        self.assertTrue(logger.propagate)
        self.assertEqual(logger.level, logging.INFO)
        self.assertEqual(self.manager.root.handlers, root_handlers)
        logger.info("once")
        for path in (self.path, other):
            self.assertEqual(path.read_text(encoding="utf-8").splitlines(), ["once"])

    def test_resolved_alias_and_conflicting_options(self):
        logger = self.logger("example")
        initial = self.attach(logger)
        alias = self.path.parent / ".." / self.path.parent.name / self.path.name
        self.assertIs(initial, self.attach(logger, alias))
        with self.assertRaisesRegex(ValueError, "different settings"):
            self.attach(self.logger("other"), backup_count=5)
        self.assertEqual(logger.handlers, [initial])

    def test_close_detaches_all_loggers_and_allows_a_fresh_handle(self):
        a = self.logger("a")
        b = self.logger("b")
        old = self.attach(a)
        self.assertIs(old, self.attach(b))
        old.close()
        self.assertEqual(a.handlers, [])
        self.assertEqual(b.handlers, [])
        self.assertIsNone(old.stream)
        new = self.attach(b)
        self.assertIsNot(old, new)
        old.close()  # stale explicit close cannot unregister the replacement
        record = a.makeRecord("a", logging.INFO, "", 0, "stale", (), None)
        old.handle(record)
        self.assertIsNone(old.stream)
        b.info("new")
        self.assertIs(self.attach(b), new)
        self.assertEqual(self.path.read_text(encoding="utf-8").splitlines(), ["new"])

    def test_emitting_does_not_resolve_paths_or_recreate_handlers(self):
        logger = self.logger("example")
        self.attach(logger)
        with patch.object(Path, "resolve", side_effect=AssertionError("resolve on emit")), patch.object(
            logging_utils, "_SharedHandler", side_effect=AssertionError("create on emit"),
        ):
            logger.info("data")
        self.assertEqual(self.path.read_text(encoding="utf-8").splitlines(), ["data"])
