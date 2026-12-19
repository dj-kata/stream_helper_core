"""Compare PCM output and timing with an old voice_audio.py checkout.

Run from the core repository: python benchmarks/voice_audio.py OLD_VOICE_AUDIO_PY
with the core package and its audio extra installed. No audio device is opened.
"""

import argparse
import ast
from io import BytesIO
from pathlib import Path
import statistics
import time
import wave

import numpy as np

from stream_helper_core import voice_audio as core


def baseline(path):
    tree = ast.parse(path.read_bytes(), filename=str(path))
    names = {"audio_output_devices", "resolve_audio_device", "wav_pcm", "apply_pan"}
    functions = [
        n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names
    ]
    if {n.name for n in functions} != names:
        raise ValueError("the supplied baseline has a different API")
    namespace = dict(np=np, wave=wave, BytesIO=BytesIO,
                     QAudioFormat=core.QAudioFormat, QMediaDevices=core.QMediaDevices)
    exec(compile(ast.Module(body=functions, type_ignores=[]), str(path), "exec"), namespace)
    return namespace


def wav_bytes(width, channels, duration):
    dtype = {1: np.dtype("u1"), 2: np.dtype("<i2"), 4: np.dtype("<i4")}[width]
    limits = np.iinfo(dtype)
    pcm = np.random.default_rng(2026).integers(
        limits.min, limits.max, size=(int(48000 * duration), channels),
        endpoint=True, dtype=dtype,
    )
    stream = BytesIO()
    with wave.open(stream, "wb") as f:
        f.setparams((channels, width, 48000, 0, "NONE", "not compressed"))
        f.writeframes(pcm.tobytes())
    return stream.getvalue()


def pipeline(module, wav, pan):
    pcm, fmt = module["wav_pcm"](wav)
    return module["apply_pan"](pcm, fmt, pan)


def stats(samples):
    return statistics.median(samples), statistics.quantiles(samples, n=100)[94]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    args = parser.parse_args()
    prev, new = baseline(args.baseline), vars(core)
    # The request uses same-environment parity, not a saved golden output.
    for width in (1, 2, 4):
        for channels in (1, 2):
            for duration in (0, 0.15):
                wav = wav_bytes(width, channels, duration)
                for pan in (-100, -35, 0, 27, 100):
                    assert pipeline(prev, wav, pan) == pipeline(new, wav, pan)
    print("60 sample-width/channel/duration/pan cases: PCM bytes and QAudioFormat identical")

    for seconds, repeats, batch in ((0.15, 41, 10), (30, 31, 1)):
        wav = wav_bytes(2, 1, seconds)
        for module in (prev, new):
            for _ in range(4):
                pipeline(module, wav, 35)
        timings = [[], []]
        for i in range(repeats):
            for index in ([0, 1] if i % 2 == 0 else [1, 0]):
                start = time.perf_counter_ns()
                for _ in range(batch):
                    pipeline((prev, new)[index], wav, 35)
                timings[index].append((time.perf_counter_ns() - start) / batch / 1e6)
        print(f"{seconds:g} s, {repeats} samples (median/p95 ms): "
              f"old {stats(timings[0])[0]:.4f}/{stats(timings[0])[1]:.4f}, "
              f"core {stats(timings[1])[0]:.4f}/{stats(timings[1])[1]:.4f}")


if __name__ == "__main__":
    main()
