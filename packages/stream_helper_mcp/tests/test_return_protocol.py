"""M1b R5/R6: real stdio, repeated same-session SDVX requests.

Only dynamic loopback listeners and synthetic snapshots are used. The deferred
return uses SDVX v1's actual publication order: inactive play with the prior
ID, play screen with no ID; then active blank play, bound screen, fresh play.
"""
import asyncio
from contextlib import asynccontextmanager
from copy import deepcopy
import json
from time import monotonic

import pytest
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

from live_samples import samples
from test_live_protocol import connect, ERAS, PLAY
from test_repeated_live import blank, no_score, now, source


def initial(t):
    start = samples("sdvx", "play", t-200)
    gap = deepcopy(start)
    gap[0].update(play_id=None, sequence=5, timestamp_ms=t-100)
    gap[0]["data"]["mode"] = "init"
    gap[2].update(sequence=6, timestamp_ms=t-100)
    blank(gap[2])
    return start, gap


def resumed(start, t, screen_seq=7, play_seq=10):
    rows = deepcopy(start)
    rows[0].update(sequence=screen_seq, timestamp_ms=t-10)
    rows[2].update(sequence=play_seq, timestamp_ms=t)
    rows[2]["data"].update(score=9876600, ex_score=5433, observed_at_ms=t)
    return rows


@asynccontextmanager
async def deferred_peer(era, outcome):
    """Observe a sole play subscriber; do not fabricate a successful OCR
    update after it closed. 100ms is producer delay, not client-side polling.
    """
    seen, closed, offered, wrong_game = [], [], [], []
    state = {}

    async def handler(ws):
        request = len(seen)
        seen.append(ws.request.path)
        try:
            if request == 0:
                state["start"], state["gap"] = initial(now())
                batch = state["start"]
            elif request == 1:
                batch = state["gap"]
            else:
                assert request == 2
                batch = deepcopy(state["gap"])
                batch[0].update(sequence=6, timestamp_ms=now())
                batch[0]["data"]["mode"] = "play"
            assert ws.request.path == "/api/v1?topics=screen,select,play,result"
            for row in batch:
                await ws.send(json.dumps(row))
            if request == 2 and outcome != "none":
                try:
                    await asyncio.wait_for(ws.wait_closed(), .1)
                except TimeoutError:
                    # Subscription survived the deferred state. Emulate OCR
                    # resolving play: blank active notification before screen,
                    # then first fresh score.
                    rows = resumed(state["start"], now())
                    intermediate = deepcopy(rows[2])
                    intermediate["sequence"] -= 1
                    blank(intermediate)
                    intermediate["data"]["active"] = True
                    if outcome == "capture_loss":
                        outage = deepcopy(batch[0])
                        outage["sequence"] = 7
                        outage["data"]["capture_ready"] = False
                        rows[0]["sequence"] = 8
                        await ws.send(json.dumps(outage))
                    for row in (intermediate, rows[0], rows[2]):
                        await ws.send(json.dumps(row))
                    offered.append(request)
            await ws.wait_closed()
        except ConnectionClosed:
            pass
        finally:
            closed.append(request)

    async def other(ws):
        wrong_game.append(ws.request.path)
        await ws.close()

    async with (serve(handler, "127.0.0.1", 0) as active,
                serve(other, "127.0.0.1", 0) as inert):
        port = active.sockets[0].getsockname()[1]
        other_port = inert.sockets[0].getsockname()[1]
        assert not {8769, 8770}.intersection({port, other_port})
        args = ["-m", "stream_helper_mcp", "--live", "--iidx-port", str(other_port),
                "--sdvx-port", str(port)]
        async with connect(era, args) as (_, call):
            async def read():
                return (await call(PLAY, "sdvx"))["data"]
            yield read, offered
    assert len(seen) == 3 and sorted(closed) == [0, 1, 2]
    assert not wrong_game


@pytest.mark.parametrize("era", ERAS)
@pytest.mark.parametrize("outcome", ["positive", "none", "capture_loss"])
def test_stdio_r5_deferred_solo_return(era, outcome):
    async def run():
        async with deferred_peer(era, outcome) as (call, offered):
            first = await call()
            assert first["freshness"] == "valid"
            gap = await call()
            assert not gap["active"]
            no_score(gap)
            started = monotonic()
            result = await call()
            elapsed = monotonic() - started
            assert elapsed < 6
            if outcome == "positive":
                assert offered == [2], "closed before first synthetic OCR"
                assert result["play_ref"] == first["play_ref"]
                assert result["active"] and result["freshness"] == "valid"
                assert result["scores"]["score"] == 9876600
            else:
                no_score(result)
                if outcome == "none":
                    assert elapsed >= .8, "deferred observation closed before deadline"
    asyncio.run(run())


@pytest.mark.parametrize("era", ERAS)
@pytest.mark.parametrize("case", ["future", "capture_loss", "select", "result"])
def test_stdio_r6_rejected_return_cannot_clear_fence(era, case):
    async def run():
        state = {}

        def begin():
            t = now()
            state["t"] = t
            state["start"], state["gap"] = initial(t)
            state["end"] = resumed(state["start"], t-30)
            if case == "future":
                state["end"][2]["timestamp_ms"] = t + 9000
                state["end"][2]["data"]["observed_at_ms"] = t + 9000
            return state["start"]

        def candidate():
            end = state["end"]
            if case == "future":
                return end
            intervening = deepcopy(state["gap"][0])
            intervening.update(sequence=6, timestamp_ms=state["t"]-60)
            if case == "capture_loss":
                intervening["data"]["capture_ready"] = False
            else:
                intervening["data"]["mode"] = case
                if case == "result":
                    intervening["data"]["score_display"] = "score"
            return [intervening] + end

        def following():
            rows = deepcopy(state["end"])
            timestamp = state["t"] - 10
            rows[2].update(sequence=12, timestamp_ms=timestamp)
            rows[2]["data"].update(score=9876700, ex_score=5434,
                                   observed_at_ms=(state["t"]-150 if case=="future" else timestamp))
            return rows

        def new_play():
            # A rejected candidate must not permanently poison new,
            # independently bound plays in the same producer session.
            timestamp = now()
            rows = resumed(state["start"], timestamp, screen_seq=8, play_seq=14)
            rows[0]["timestamp_ms"] = timestamp
            rows[0]["play_id"] = rows[2]["play_id"] = "demo-sdvx-3"
            return rows

        scripts = [begin, lambda: state["gap"], candidate]
        if case != "future":
            scripts.append(lambda: state["end"])
        scripts.extend((following, new_play))
        async with source("sdvx", era, scripts) as call:
            first = await call()
            assert first["freshness"] == "valid"
            assert not (await call())["active"]
            for _ in scripts[2:-1]:
                no_score(await call())
            recovered = await call()
            assert recovered["active"] and recovered["freshness"] == "valid"
            assert recovered["play_ref"] != first["play_ref"]
            assert recovered["scores"]["score"] == 9876600
    asyncio.run(run())
