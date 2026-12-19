"""Run with PYTHONPATH=src python benchmarks/state_publish.py (no network)."""

import asyncio
import json
from math import ceil
from statistics import median
from time import perf_counter_ns
from unittest.mock import patch

from stream_helper_core.state_publisher import StatePublisher


class Sink:
    def __init__(self):
        self.values = []

    async def send(self, payload):
        self.values.append(json.loads(payload)["seq"])


async def measure(mode, count):
    encoded = 0

    def encode(key, value):
        nonlocal encoded
        encoded += 1
        return json.dumps(value, ensure_ascii=False, allow_nan=False)

    pub = StatePublisher(["a", "b"], encode=encode)
    peers = [Sink() for _ in range(mode)]
    for peer in peers:
        pub.attach(peer, ["b" if mode == 1 else "a"])

    data = ["abcdefghij" * 60] * 200
    for i in range(10):
        pub.publish("a", {"seq": i, "data": data})
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    for peer in peers:
        peer.values.clear()
    encoded = 0
    times = []
    loop = asyncio.get_running_loop()
    with patch.object(loop, "call_soon_threadsafe", wraps=loop.call_soon_threadsafe) as reserve:
        for i in range(count):
            value = {"seq": i, "data": data}
            start = perf_counter_ns()
            ok = pub.publish("a", value)
            times.append((perf_counter_ns() - start) / 1e6)
            assert ok
        pending = len(pub._pending.items)
        reservations = reserve.call_count

    await asyncio.sleep(0)
    await asyncio.sleep(0)
    latest = json.loads(pub._latest["a"].payload)["seq"]
    assert latest == count - 1
    assert all(p.values == ([latest] if mode == 3 else []) for p in peers)
    assert (reservations, pending, encoded) == (1, 1, count)
    print(mode, count, reservations, pending, encoded, f"{sum(times):.2f}",
          f"{median(times):.4f}", f"{sorted(times)[ceil(.95 * count)-1]:.4f}", latest,
          sum(len(p.values) for p in peers), flush=True)
    await pub.aclose()


async def main():
    print("peers n reserved pending encoded total_ms p50_ms p95_ms latest sends")
    for count in (100, 1000, 10000):
        for mode in (0, 1, 3):
            await measure(mode, count)


if __name__ == "__main__":
    asyncio.run(main())
