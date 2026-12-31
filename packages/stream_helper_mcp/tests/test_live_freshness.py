"""M0 R2: real loopback WS, deterministic app timestamp and clock bracket."""
import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
import json

import pytest
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

from stream_helper_mcp.freshness import Sample, TTL_MS
from stream_helper_mcp.live import LiveService
from stream_helper_mcp.service import utc_ms
from stream_helper_mcp.transport import Transport
from live_samples import samples


class Peer:
    def __init__(self, game, age):
        self.game = game
        self.sample = Sample(1_800_000_000_000, 20_000_000_000, 1)
        self.rows = samples(game, "play", self.sample.wall_ms)
        self.play = self.rows[2]["data"]
        self.play["observed_at_ms"] -= age
        self.received = asyncio.Event()
        self.delay = None
        self.drop = False

    def clock(self):
        self.received.set()
        return self.sample

    def advance(self, ms, ns=None):
        self.sample = replace(self.sample, wall_ms=self.sample.wall_ms + ms,
                              mono_ns=self.sample.mono_ns + (ms * 1_000_000 if ns is None else ns))

    async def send(self, ws):
        try:
            for row in self.rows:
                if row["type"] == "result" and self.delay:
                    # Don't allow the collection to complete until Transport
                    # has sampled the play clock, then advance before result.
                    await asyncio.wait_for(self.received.wait(), 2)
                    self.advance(*self.delay)
                if self.drop and row["type"] == "play":
                    return
                await ws.send(json.dumps(row))
                if "topics=screen," not in ws.request.path:
                    break
            await ws.wait_closed()
        except ConnectionClosed:
            pass

    @asynccontextmanager
    async def connected(self):
        async with serve(self.send, "127.0.0.1", 0) as listener:
            port = listener.sockets[0].getsockname()[1]
            async with serve(self.send, "127.0.0.1", 0) as other:
                alt = other.sockets[0].getsockname()[1]
                ports = (port, alt) if self.game == "iidx" else (alt, port)
                self.service = LiveService(Transport(*ports), self.clock)
                yield self

    async def read(self, name="get_current_play"):
        response = await self.service.call_live(name, self.game)
        assert response.source_mode == "live" and "SYNTHETIC_ONLY" not in response.warnings
        return response.data


@pytest.mark.parametrize("game", ["iidx", "sdvx"])
@pytest.mark.parametrize("age", [0, 1, 999, 1000, 1001, 4999, 5000])
def test_r2_wire_age(game, age):
    async def run():
        async with Peer(game, age).connected() as peer:
            view = await peer.read()
            valid = age < TTL_MS[game]
            assert view.score_observed_at == utc_ms(peer.play["observed_at_ms"])
            assert view.freshness == ("valid" if valid else "expired")
            assert view.age_ms == age and view.scores.valid is valid
            assert (view.scores.ex_score is not None) is valid
            assert view.music.title == "Sample" and view.selected_chart is None
    asyncio.run(run())


@pytest.mark.parametrize("game,age,delay,state", [
    ("sdvx", 999, (1, 500_000), "expired"),
    ("sdvx", 900, (200, None), "expired"),
    ("iidx", 4999, (1, None), "expired"),
    *[(game, ttl - 1, (0, ns), state) for game, ttl in TTL_MS.items()
      for ns, state in [(999_998, "valid"), (999_999, "expired")]],
])
def test_r2_waiting_for_result_topic(game, age, delay, state):
    async def run():
        async with Peer(game, age).connected() as peer:
            peer.delay = delay
            view = await peer.read()
            assert view.freshness == state and view.age_ms == age + delay[0]
            assert view.valid_for_ms == 0
            assert (view.scores.ex_score is not None) == (state == "valid")
    asyncio.run(run())


@pytest.mark.parametrize("game", ["iidx", "sdvx"])
def test_r2_snapshot_heartbeat_disconnect(game):
    async def run():
        async with Peer(game, TTL_MS[game]-1).connected() as peer:
            assert (await peer.read()).freshness == "valid"
            for name in ("get_status", "get_capabilities"):
                assert (await peer.read(name)).real_connection == "observed"
            peer.advance(0, 999_998)
            for row in peer.rows:
                row["sequence"] += 1
            assert (await peer.read()).freshness == "valid"
            peer.advance(0, 1)
            assert (await peer.read()).freshness == "expired"
            peer.advance(5)
            peer.play["observed_at_ms"] = peer.sample.wall_ms
            for row in peer.rows:
                row["sequence"] += 1
                row["timestamp_ms"] += 5
            assert (await peer.read()).freshness == "valid"
            peer.drop = True
            assert (await peer.read()).scores is None
            peer.drop = False
            assert (await peer.read()).freshness != "valid"
    asyncio.run(run())


@pytest.mark.parametrize("game", ["iidx", "sdvx"])
@pytest.mark.parametrize("problem", ["future", "missing", "rollback", "jump", "lost"])
def test_r2_clock_and_capture(game, problem):
    async def run():
        async with Peer(game, 10).connected() as peer:
            if problem == "future":
                peer.play["observed_at_ms"] = peer.sample.wall_ms + 1
            elif problem == "missing":
                peer.play["observed_at_ms"] = None
            elif problem == "lost":
                peer.rows[0]["data"]["capture_ready"] = False
            else:
                peer.delay = (-1, 0) if problem == "rollback" else (0, 100_000_000)
            result = await peer.read()
            assert result.freshness not in ("valid", "expired") and result.scores is None
            if problem in ("future", "lost"):
                peer.rows[0]["data"]["capture_ready"] = True
                peer.rows[0]["sequence"] += 1
                peer.advance(5)
                assert (await peer.read()).freshness != "valid"
    asyncio.run(run())


def test_r2_display_switch_and_no_score():
    async def run():
        async with Peer("sdvx", 0).connected() as peer:
            for display, normal, ex in [
                (None, None, None), ("score", 1, None), ("ex_score", None, 0),
                ("score", 0, 1), ("score", None, None),
            ]:
                peer.advance(1)
                for row in peer.rows:
                    row["sequence"] += 1
                    row["timestamp_ms"] += 1
                observed = normal is not None or ex is not None
                peer.play.update(score_display=display, score=normal, ex_score=ex,
                                 score_valid=normal is not None, ex_score_valid=ex is not None,
                                 valid=normal is not None and ex is not None,
                                 observed_at_ms=peer.sample.wall_ms if observed else None)
                view = await peer.read()
                assert view.active and view.freshness == ("valid" if observed else "unavailable")
                assert (view.scores.score, view.scores.ex_score) == (normal, ex)
                assert view.scores.valid == (normal is not None and ex is not None)
                if not observed:
                    assert view.score_observed_at is view.age_ms is view.valid_for_ms is None
    asyncio.run(run())


@pytest.mark.parametrize("game", ["iidx", "sdvx"])
@pytest.mark.parametrize("transition", ["session", "inactive", "no_score"])
def test_r2_prior_play_fenced(game, transition):
    async def run():
        async with Peer(game, 0).connected() as peer:
            assert (await peer.read()).freshness == "valid"
            original = peer.play.copy()
            if transition == "session":
                for row in peer.rows:
                    row["session_id"] = "other"
            elif transition == "inactive":
                peer.play["active"] = False
            else:
                peer.play.update(valid=False, observed_at_ms=None, ex_score=None)
                if game == "sdvx":
                    peer.play.update(score=None, score_valid=False, ex_score_valid=False)
            peer.rows[2]["sequence"] += 1
            assert (await peer.read()).freshness != "valid"
            peer.play.update(original)
            peer.rows[2]["sequence"] += 1
            assert (await peer.read()).freshness != "valid"
    asyncio.run(run())


def test_r2_ex_zero_expires():
    async def run():
        async with Peer("sdvx", 999).connected() as peer:
            peer.play.update(valid=False, score_display="ex_score", score=None,
                             score_valid=False, ex_score=0)
            view = await peer.read()
            assert view.scores.ex_score == 0 and view.scores.ex_score_valid
            peer.advance(1)
            expired = await peer.read()
            assert expired.freshness == "expired" and expired.scores.ex_score is None
            assert not expired.scores.ex_score_valid and expired.scores.score is None
            assert expired.score_observed_at == view.score_observed_at
    asyncio.run(run())
