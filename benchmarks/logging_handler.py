"""Compare steady-state output to a directly attached RotatingFileHandler.

From the checkout, with the package installed:
    python -B benchmarks/logging_handler.py
"""

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
from statistics import median, quantiles
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from stream_helper_core.logging_utils import attach_rotating_file_handler


def main():
    formatter = logging.Formatter(
        "[%(asctime)s] [%(levelname)s] %(filename)s:%(lineno)d:%(funcName)s - %(message)s"
    )
    results = {"direct": [], "shared": []}
    count = 5000
    with TemporaryDirectory() as directory:
        for trial in range(27):
            order = ("direct", "shared") if trial % 2 == 0 else ("shared", "direct")
            for variant in order:
                path = Path(directory) / variant
                logger = logging.Logger("benchmark", logging.DEBUG)
                if variant == "direct":
                    handler = RotatingFileHandler(
                        path, maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8",
                    )
                    handler.setFormatter(formatter)
                    logger.addHandler(handler)
                else:
                    handler = attach_rotating_file_handler(
                        logger, path, max_bytes=2 * 1024 * 1024, backup_count=3, formatter=formatter,
                    )
                try:
                    begin = perf_counter_ns()
                    for step in range(count):
                        logger.info("representative log entry %04d", step)
                    per_record = (perf_counter_ns() - begin) / (count * 1000)
                finally:
                    logger.removeHandler(handler)
                    handler.close()
                assert len(path.read_text(encoding="utf-8").splitlines()) == count
                path.unlink()
                if trial >= 3:
                    results[variant].append(per_record)

    for variant, values in results.items():
        q95 = quantiles(values, n=20, method="inclusive")[18]
        print(f"{variant}: median {median(values):.2f} μs, p95 {q95:.2f} μs per record")


if __name__ == "__main__":
    main()
