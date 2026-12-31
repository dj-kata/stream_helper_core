"""M1b review: repeat real stdio requests against one unchanged producer session.

All fixtures use the existing public v1 fields; only the requested topics are
sent. Timestamps are assigned at the first connection, not process launch, so
SDK startup time doesn't consume the SDVX score budget.
"""
import asyncio
from contextlib import asynccontextmanager
from copy import deepcopy
import json
import time
import pytest

from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

from live_samples import samples
from test_live_protocol import connect, ERAS, GAMES, PLAY, RESULT


def now():
    return time.time_ns() // 1_000_000


@asynccontextmanager
async def source(game, era, scripts):
    pending = iter(scripts)
    count = 0

    async def handler(ws):
        nonlocal count
        count += 1
        batch = next(pending)
        if callable(batch):
            batch = batch()
        topics = ws.request.path.split("=")[1].split(",")
        try:
            for row in batch:
                if row["type"] in topics:
                    await ws.send(json.dumps(row))
            await ws.wait_closed()
        except ConnectionClosed:
            pass

    other_game = next(g for g in GAMES if g != game)

    async def other(ws):
        await ws.send(json.dumps(samples(other_game, "inactive")[0]))
        await ws.wait_closed()

    async with (serve(handler, "127.0.0.1", 0) as primary,
                serve(other, "127.0.0.1", 0) as secondary):
        ports = {g: s.sockets[0].getsockname()[1]
                 for g, s in ((game, primary), (other_game, secondary))}
        assert not {8769, 8770}.intersection(ports.values())
        args = ["-m", "stream_helper_mcp", "--live",
                "--iidx-port", str(ports["iidx"]), "--sdvx-port", str(ports["sdvx"])]
        async with connect(era, args) as (_, call):
            async def view(tool=PLAY, target=game):
                return (await call(tool, target))["data"]
            yield view
        assert count == len(scripts)


def no_result(view):
    assert view["result_status"] == "unavailable"
    assert view["metrics"] is view["previous"] is view["play_ref"] is view["music"] is None
    assert view["confirmation_sequence"] is None


def no_score(view):
    assert view["freshness"] != "valid"
    score = view["scores"]
    if score is not None:
        assert score["ex_score"] is None
        if "score" in score:
            assert score["score"] is None


@pytest.mark.parametrize("era", ERAS)
@pytest.mark.parametrize("game", GAMES)
def test_stdio_r2_older_result_rejected_then_current_recovers(era, game):
    async def run():
        t = now()
        start = samples(game, "play", t - 1000)
        start[0].update(sequence=3, play_id="B")
        wrong = samples(game, "confirmed", t)
        wrong[2].update(timestamp_ms=t-3000, play_id="A")
        wrong[3].update(timestamp_ms=t-2000, play_id="A")
        # Repeated stale A cannot become valid simply because B was
        # displaced by an earlier rejected request.
        replay = deepcopy(wrong)
        correct = deepcopy(wrong)
        correct[2].update(sequence=6, timestamp_ms=t, play_id="B")
        correct[3].update(sequence=6, timestamp_ms=t, play_id="B")
        correct[3]["data"]["confirmation_sequence"] = 6
        fresh = samples(game, "confirmed", t+1)
        for row in fresh:
            row["session_id"] += "-next"
        async with source(game, era, [start, wrong, replay, correct, fresh]) as view:
            if game == "iidx":
                status = await view("get_status", "all")
                assert next(r for r in status["games"] if r["game"]==game)["data"]["mode"]=="play"
            else:
                assert (await view("get_capabilities"))["mode"]=="play"
            no_result(await view(RESULT))
            no_result(await view(RESULT))
            positive = await view(RESULT)
            assert positive["result_status"] == "confirmed"
            assert positive["metrics"]["ex_score"] == (2165 if game=="iidx" else 5432)
            assert (await view(RESULT))["result_status"] == "confirmed"

    asyncio.run(run())


def blank(row):
    row["data"].update(active=False, valid=False, score_valid=False,
                       ex_score_valid=False, score_display=None,
                       score=None, ex_score=None, observed_at_ms=None)


@pytest.mark.parametrize("era", ERAS)
def test_stdio_r3_same_play_new_observation(era):
    async def run():
        state = {}

        def begin():
            t = now()
            rows = samples("sdvx", "play", t-500)
            state["start"] = rows
            state["t"] = t
            return rows

        def gap():
            t = state["t"]
            rows = samples("sdvx", "play", t-350)
            rows[0].update(sequence=5, play_id=None)
            rows[0]["data"]["mode"] = "init"
            rows[2]["sequence"] = 6
            blank(rows[2])
            for idx in (1, 3):
                rows[idx] = state["start"][idx]
            return rows

        def resume():
            rows = samples("sdvx", "play")
            rows[0]["sequence"] = 6
            rows[2]["sequence"] = 10
            rows[2]["data"].update(score=9876600, ex_score=5433)
            for idx in (1, 3):
                rows[idx] = state["start"][idx]
            return rows

        async with source("sdvx", era, [begin, gap, resume]) as view:
            initial = await view()
            assert initial["freshness"] == "valid"
            in_gap = await view()
            assert not in_gap["active"]
            no_score(in_gap)
            resumed = await view()
            assert resumed["active"] and resumed["freshness"] == "valid"
            assert resumed["play_ref"] == initial["play_ref"]
            assert resumed["scores"]["score"] == 9876600

    asyncio.run(run())


@pytest.mark.parametrize("era", ERAS)
@pytest.mark.parametrize("game", GAMES)
def test_stdio_r4_same_observation_conflict_and_recovery(era, game):
    async def run():
        state = {}

        def begin():
            state["start"] = samples(game, "play", now()-10)
            return state["start"]

        def repeat(sequence, changed=False, fresh=False):
            rows = deepcopy(state["start"])
            play = rows[2]
            play["sequence"] = sequence
            play["timestamp_ms"] = now()
            if changed:
                if game == "iidx":
                    play["data"]["judge"]["pg"] += 1
                    play["data"]["ex_score"] += 2
                else:
                    play["data"]["score"] += 1
            if fresh:
                play["data"]["observed_at_ms"] = now()
            return rows

        scripts = [begin, lambda: repeat(6, True), lambda: repeat(8),
                   lambda: repeat(10, True, True)]
        async with source(game, era, scripts) as view:
            initial = await view()
            assert initial["freshness"] == "valid"
            no_score(await view())
            no_score(await view())
            recovered = await view()
            assert recovered["freshness"] == "valid"
            assert recovered["play_ref"] == initial["play_ref"]
            assert recovered["scores"]["ex_score"] == (2167 if game=="iidx" else 5432)
            if game=="sdvx":
                assert recovered["scores"]["score"] == 9876544

    asyncio.run(run())
