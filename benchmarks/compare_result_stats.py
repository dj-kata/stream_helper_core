"""Compare a disposable four-helper migration against the original app writer."""
from __future__ import annotations

import argparse
import ast
from contextlib import ExitStack, chdir, contextmanager
from dataclasses import dataclass
from itertools import product
from importlib.util import module_from_spec, spec_from_file_location
import logging
from math import ceil
from pathlib import Path
import platform
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from types import ModuleType
from unittest.mock import patch


BASELINE = "519a41a36289b23f05fbd18375ecddb09b99d6ea"
WRITER = "src/result_stats_writer.py"
HELPERS = ("load_font", "truncate_text", "draw_rounded_rectangle", "draw_text_with_glow")


def read_at(app, revision, path):
    return subprocess.check_output(
        ["git", "-C", str(app), "show", f"{revision}:{path}"], text=True, encoding="utf-8"
    )


def writer_at(app, revision, name):
    module = ModuleType(name)
    exec(compile(read_at(app, revision, WRITER), f"{revision}:{WRITER}:{name}", "exec"), vars(module))
    return module.ResultStatsWriter


def construct(cls, font_mode, font_path):
    if font_mode == "system":
        return cls()

    from PIL import ImageFont

    def load(size=28, bold=False):
        return ImageFont.truetype(str(font_path), size) if font_path else ImageFont.load_default()

    with patch.object(cls, "_load_font", staticmethod(load)):
        return cls()


def fonts(writer):
    return {
        name: (
            font.getname() if hasattr(font, "getname") else type(font).__name__,
            getattr(font, "path", None) if isinstance(getattr(font, "path", None), str) else "Pillow default",
            getattr(font, "size", None),
        )
        for name, font in vars(writer).items() if name.endswith("_font")
    }


def check_image(before, after, label):
    if (before.mode, before.size) != (after.mode, after.size) or before.tobytes() != after.tobytes():
        raise SystemExit(f"PIXEL MISMATCH: {label} ({before.mode}/{before.size} vs {after.mode}/{after.size})")


def summary(samples):
    return [median(samples), sorted(samples)[ceil(len(samples) * .95) - 1]]


def timed(draw, output, pairs, repeats):
    samples = [[], []]
    slower = 0
    for trial in range(pairs):
        group = [[], []]
        for repeat in range(repeats):
            order = (0, 1) if (trial + repeat) % 2 == 0 else (1, 0)
            for side in order:
                started = perf_counter_ns()
                image = draw[side]()
                if output:
                    image.save(output[side], format="PNG")
                group[side].append((perf_counter_ns() - started) / 1e6)
        slower += median(group[1]) > median(group[0])
        for pooled, batch in zip(samples, group):
            pooled.extend(batch)
    return summary(samples[0]), summary(samples[1]), slower, len(samples[0])


@contextmanager
def comparison_workspace():
    # App imports can open log files relative to this directory. Close them
    # before removing it, including when a comparison exits on a mismatch.
    with TemporaryDirectory(prefix="result-draw-") as temp, chdir(temp), ExitStack() as stack:
        stack.callback(logging.shutdown)
        yield temp


def main():
    import PIL
    from PIL import Image

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", required=True, type=Path, help="Path to an isolated inf_daken_counter_obsw Git checkout")
    parser.add_argument("--base", default=BASELINE, help="Git revision before the migration")
    parser.add_argument("--font", type=Path, help="Use same explicit TTF/TTC for the primary font mode instead of Windows lookup")
    parser.add_argument("--pairs", type=int, default=10)
    parser.add_argument("--repeats", type=int, default=6)
    args = parser.parse_args()
    if args.pairs < 2 or args.repeats < 1:
        parser.error("use at least 2 pairs and 1 repeat")
    app = args.app.resolve()
    font_path = args.font.resolve() if args.font else None
    revision = subprocess.check_output(
        ["git", "-C", str(app), "rev-parse", f"{args.base}^{{commit}}"], text=True
    ).strip()
    checkout = subprocess.check_output(["git", "-C", str(app), "rev-parse", "HEAD"], text=True).strip()
    if checkout != revision:
        parser.error(f"the disposable app checkout must be at the baseline revision {revision}; found {checkout}")
    sys.path.insert(0, str(app))
    helper_file = Path(__file__).resolve().parents[1] / "src/stream_helper_core/image_draw.py"
    spec = spec_from_file_location("_candidate_image_draw", helper_file)
    if not spec or spec.loader is None:
        raise SystemExit(f"candidate helper not found: {helper_file}")
    image_draw = module_from_spec(spec)
    spec.loader.exec_module(image_draw)
    print(f"OS={platform.platform()} Python={platform.python_version()} Pillow={PIL.__version__}")
    print(f"baseline={revision}:{WRITER} candidate={image_draw.__file__}")
    print(f"pairs={args.pairs} repeats_per_side={args.repeats}; PNG save includes file close but not fsync")
    print("median/p95 pool individual samples across groups; p95 uses nearest rank")

    with comparison_workspace() as temp:
        baseline = writer_at(app, revision, "_old_result_stats")
        candidate = writer_at(app, revision, "_new_result_stats")
        for name in HELPERS:
            old = getattr(baseline, "_" + name)
            new = getattr(image_draw, name)
            if old is new or old.__module__ == new.__module__:
                raise SystemExit(f"expected distinct implementations for {name}")
            setattr(candidate, "_" + name, staticmethod(new))

        # Read just the pinned fixture declarations: the preview module also
        # imports the OCR stack and external result packages, neither is needed.
        from src.classes import average_release, clear_lamp, difficulty, play_style

        scope = dict(dataclass=dataclass, average_release=average_release,
                     clear_lamp=clear_lamp, difficulty=difficulty, play_style=play_style)
        for filename, names in (
            ("src/result.py", {"BpiArenaAverage"}),
            ("misc/preview_result_stats.py", {"PreviewSongInfo", "build_sample"}),
        ):
            tree = ast.parse(read_at(app, revision, filename), filename=filename)
            declarations = [node for node in tree.body if getattr(node, "name", None) in names]
            if {node.name for node in declarations} != names:
                raise SystemExit(f"sample declarations missing: {filename}: {names}")
            exec(compile(ast.Module(body=declarations, type_ignores=[]), filename, "exec"), scope)
        samples = {style: scope["build_sample"](style) for style in ("sp", "dp")}
        base_image = Image.new("RGB", (1920, 1080), (38, 57, 73))
        primary = "explicit" if font_path else "system"
        output = tuple(Path(temp) / f"{side}.png" for side in ("old", "new"))
        initialized = {}
        for mode in (primary, "default"):
            writers = []
            init_ms = []
            for cls in (baseline, candidate):
                started = perf_counter_ns()
                # When forcing default regardless of Windows fonts, omit the override path.
                writer = construct(cls, mode, font_path if mode == primary else None)
                init_ms.append((perf_counter_ns() - started) / 1e6)
                writers.append(writer)
            initialized[mode] = writers
            selected = [fonts(writer) for writer in writers]
            if selected[0] != selected[1]:
                raise SystemExit(f"FONT MISMATCH: {mode} {selected}")
            print(f"font_mode={mode} loaded={selected[0]} init_ms={init_ms[0]:.3f}/{init_ms[1]:.3f}")

        checks = 0
        for mode, style, title, position in product(
            initialized, samples, ("normal", "long", "empty"), ("top", (600, 405))
        ):
            keys = samples[style] | {"position": position}
            if title == "long":
                keys["title"] = "A very long 日英混在タイトル / " * 10
            elif title == "empty":
                keys["title"] = ""
            images = tuple(writer.write_statistics(base_image, **keys) for writer in initialized[mode])
            label = f"{mode}/{style}/{title}/{position}"
            check_image(*images, label)
            for image, path in zip(images, output):
                image.save(path, format="PNG")
            with Image.open(output[0]) as before, Image.open(output[1]) as after:
                check_image(before, after, label + "/decoded PNG")
            checks += 1
        print(f"{checks} input cases match (size, mode, all raw and decoded PNG pixels)")

        # Preset primary fonts; constructors and warmup are excluded from steady-state timings.
        for style, save in product(samples, (False, True)):
            drawers = [
                lambda writer=writer: writer.write_statistics(base_image, **samples[style])
                for writer in initialized[primary]
            ]
            for side, draw in enumerate(drawers):
                for _ in range(3):
                    image = draw()
                    if save:
                        image.save(output[side], format="PNG")
            old, new, slower, count = timed(drawers, output if save else None, args.pairs, args.repeats)
            print(
                f"{style.upper():2} {'draw+PNG' if save else 'draw':8} "
                f"median/p95 ms {old[0]:.3f}/{old[1]:.3f} -> {new[0]:.3f}/{new[1]:.3f}; "
                f"n={count} per side; candidate median higher in {slower}/{args.pairs} groups"
            )


if __name__ == "__main__":
    main()
