"""Independent clock and event-synchronized deferred SDVX return regressions."""
import asyncio
from copy import deepcopy
import json

import pytest
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

from stream_helper_mcp.freshness import Sample
from stream_helper_mcp.live import LiveService
from stream_helper_mcp.transport import Transport
from test_return_protocol import initial, resumed, PLAY

T = 1_800_000_000_000


@pytest.mark.parametrize("case", ["future", "capture", "select", "result", "clock_jump", "conflict"])
def test_failed_resume_does_not_commit(case):
    class Feed:
        rows = []
        clock = Sample(T, 2_000_000_000)
        jump = False

        async def fetch(self, game, tool, *, on_play):
            for row in self.rows:
                if row["type"] == "play":
                    on_play()
            if self.jump:
                self.clock = Sample(T, 2_100_000_000)
            return self.rows

    async def run():
        source = Feed()
        live = LiveService(source, lambda: source.clock)

        async def read(rows):
            source.rows = rows
            return (await live.call_live(PLAY, "sdvx")).data

        first, gap = initial(T)
        assert (await read(first)).freshness == "valid"
        assert not (await read(gap)).active
        candidate = resumed(first, T-30)
        prefix = []
        if case == "future":
            candidate[2]["timestamp_ms"] = candidate[2]["data"]["observed_at_ms"] = T + 9000
        elif case == "clock_jump":
            source.jump = True
        elif case == "conflict":
            previous = deepcopy(candidate[2])
            previous["sequence"] -= 1
            previous["data"]["score"] -= 1
            prefix.append(previous)
        else:
            mid = deepcopy(gap[0])
            mid.update(sequence=6, timestamp_ms=T-60)
            if case == "capture":
                mid["data"]["capture_ready"] = False
            else:
                mid["data"]["mode"] = case
            prefix.append(mid)
        assert (await read(prefix + candidate)).freshness != "valid"
        assert live._decoder["sdvx"]._ended
        source.jump = False
        again = deepcopy(candidate)
        again[2].update(sequence=12, timestamp_ms=T)
        again[2]["data"]["observed_at_ms"] = T if prefix and case != "conflict" else T-150
        assert (await read(again)).freshness != "valid"
        assert live._decoder["sdvx"]._ended
        if case != "clock_jump":
            source.clock = Sample(T+100, 2_100_000_000)
            new = resumed(first, T+100, screen_seq=8, play_seq=14)
            new[0]["play_id"] = new[2]["play_id"] = "next"
            assert (await read(new)).freshness == "valid"
    asyncio.run(run())


@pytest.mark.parametrize("case", ["cancel", "disconnect", "different", "leave", "lost", "timeout"])
def test_pending_subscription_is_finite(monkeypatch, case):
    from stream_helper_mcp import transport
    async def run():
        waiting, closed = asyncio.Event(), asyncio.Event()
        original = transport._ocr_pending

        def signal(row):
            ret = original(row)
            if ret:
                waiting.set()
            return ret

        monkeypatch.setattr(transport, "_ocr_pending", signal)
        monkeypatch.setattr(transport, "_OBSERVE", 0.3)
        first, gap = initial(T)
        gap[0].update(sequence=6, timestamp_ms=T-50)
        gap[0]["data"]["mode"] = "play"

        async def handle(ws):
            try:
                for row in gap:
                    await ws.send(json.dumps(row))
                await asyncio.wait_for(waiting.wait(), 2)
                if case == "disconnect":
                    await ws.close(1011)
                elif case in ("different", "leave", "lost"):
                    update = resumed(first, T)
                    if case == "different":
                        update[2]["play_id"] = "other"
                        await ws.send(json.dumps(update[2]))
                    else:
                        if case == "leave":
                            update[0]["data"]["mode"] = "select"
                        else:
                            update[0]["data"]["capture_ready"] = False
                        await ws.send(json.dumps(update[0]))
                await ws.wait_closed()
            except ConnectionClosed:
                pass
            finally:
                closed.set()

        async with serve(handle, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            assert port not in (8769, 8770)
            live = LiveService(Transport(sdvx_port=port), lambda: Sample(T, 1))
            job = asyncio.create_task(live.call_live(PLAY, "sdvx"))
            await asyncio.wait_for(waiting.wait(), 2)
            if case == "cancel":
                job.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await job
            else:
                assert (await job).data.freshness != "valid"
            await asyncio.wait_for(closed.wait(), 2)
            assert not live._busy and live.transport._active == 0
    asyncio.run(run())
