"""Contract checks for the stand-alone drawing comparison CLI."""

from importlib.util import module_from_spec, spec_from_file_location
import logging
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch


spec = spec_from_file_location(
    "_compare_result_stats_tests",
    Path(__file__).resolve().parents[1] / "benchmarks" / "compare_result_stats.py",
)
compare = module_from_spec(spec)
spec.loader.exec_module(compare)


class CompareResultStatsTests(TestCase):
    def test_timing_pools_samples_and_counts_group_medians(self):
        # Pooled p95 for the old writer is 12 ms, not the median of the
        # six-sample groups' maxima (6 and 12).
        samples = [iter(range(1, 13)), iter([2, 3, 4, 5, 6, 7, 1, 2, 3, 4, 5, 6])]
        elapsed_ns = 0
        visited = []

        def draw(side):
            nonlocal elapsed_ns
            visited.append(side)
            elapsed_ns += next(samples[side]) * 1_000_000

        with patch.object(compare, "perf_counter_ns", side_effect=lambda: elapsed_ns):
            old, new, slower, count = compare.timed(
                [lambda: draw(0), lambda: draw(1)], None, pairs=2, repeats=6,
            )
        self.assertEqual((old, new, slower, count), ([6.5, 12.0], [4.0, 7.0], 1, 12))
        self.assertEqual(visited, [0, 1, 1, 0] * 3 + [1, 0, 0, 1] * 3)

    def _check_workspace(self, fail):
        test = self
        initial_cwd = Path.cwd()
        handler = None
        removed = []
        error = SystemExit("PIXEL MISMATCH: test fixture")

        class CheckedDirectory(TemporaryDirectory):
            def __exit__(self, exc_type, exc, tb):
                test.assertEqual(Path.cwd(), initial_cwd)
                test.assertIsNone(handler.stream)
                super().__exit__(exc_type, exc, tb)
                removed.append(not Path(self.name).exists())

        def run():
            nonlocal handler
            with compare.comparison_workspace() as folder:
                handler = logging.FileHandler(Path(folder) / "comparison.log")
                if fail:
                    raise error

        with (
            patch.object(compare, "TemporaryDirectory", CheckedDirectory),
            # Do not shut down handlers owned by the unittest runner.
            patch.object(compare.logging, "shutdown", side_effect=lambda: handler.close()) as shutdown,
        ):
            if fail:
                with self.assertRaises(SystemExit) as raised:
                    run()
                self.assertIs(raised.exception, error)
            else:
                run()
            shutdown.assert_called_once_with()
        self.assertEqual(removed, [True])

    def test_workspace_closes_logs_on_normal_return(self):
        self._check_workspace(fail=False)

    def test_workspace_closes_logs_without_masking_pixel_mismatch(self):
        self._check_workspace(fail=True)
