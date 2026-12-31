"""M1b R1: event-synchronized synthetic SDVX subscription/OCR lifecycle."""
import asyncio
from contextlib import asynccontextmanager
from copy import deepcopy
import json
import time

import pytest
from websockets.asyncio.server import serve
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from stream_helper_mcp import transport as t
from stream_helper_mcp.live import LiveService
from live_samples import samples


def blank(row):
    row["data"].update(valid=False, score_valid=False, ex_score_valid=False,
                       score_display=None, score=None, ex_score=None, observed_at_ms=None)


def score(row, variant):
    p = row["data"]
    if variant == "ex_zero":
        p.update(valid=False, score_valid=False, score=None, score_display="ex_score",
                 ex_score_valid=True, ex_score=0)
    elif variant == "normal_only":
        p.update(valid=False, ex_score_valid=False, ex_score=None)


class Source:
    def __init__(self, variant, existing=False, initially_valid=False):
        self.variant = variant
        self.existing = existing
        self.initially_valid = initially_valid
        self.waited = asyncio.Event()
        self.closed = asyncio.Event()
        self.opens = self.closes = self.ocr = self.other = 0
        self.elapsed = []

    async def send(self, ws):
        if ws.request.path.endswith("topics=play"):
            self.other += 1
            await ws.wait_closed()
            return
        self.opens += 1
        start = time.monotonic()
        self.closed.clear()
        self.waited.clear()
        try:
            now = time.time_ns() // 1_000_000
            initial = samples("sdvx", "play", now)
            for row in initial:
                row["sequence"] += self.opens * 10
            if self.initially_valid or self.existing:
                score(initial[2], self.variant)
            else:
                blank(initial[2])
            for row in initial:
                await ws.send(json.dumps(row))
                if ws.request.path.endswith("topics=screen"):
                    break

            # Deterministically emit only after the client has seen the whole
            # initial snapshot and decided it needs OCR. No timing-dependent sleep.
            if not (self.initially_valid or self.existing or ws.request.path.endswith("topics=screen")):
                wait = asyncio.create_task(self.waited.wait())
                closed = asyncio.create_task(ws.wait_closed())
                try:
                    done, _ = await asyncio.wait((wait, closed), return_when=asyncio.FIRST_COMPLETED)
                    if wait not in done or ws.close_code is not None:
                        return
                    update = deepcopy(initial[0] if self.variant in ("screen", "capture") else initial[2])
                    update["sequence"] += 1
                    update["timestamp_ms"] = time.time_ns() // 1_000_000
                    if self.variant == "screen":
                        update["data"]["mode"] = "select"
                        update["play_id"] = None
                    elif self.variant == "capture":
                        update["data"]["capture_ready"] = False
                    elif self.variant == "disconnect":
                        await ws.close(1011)
                        return
                    elif self.variant in ("cancel", "no_update"):
                        await ws.wait_closed()
                        return
                    else:
                        fresh = samples("sdvx", "play", update["timestamp_ms"])[2]
                        # Distinct samples even on coarse Windows clocks.
                        fresh["data"]["observed_at_ms"] -= max(0, 5 - self.opens)
                        update["data"] = fresh["data"]
                        score(update, self.variant)
                        if self.variant == "other_play":
                            update["play_id"] = "other-play"
                        if self.variant == "other_session":
                            update["session_id"] = "other-session"
                        self.ocr += 1
                    await ws.send(json.dumps(update))
                finally:
                    for task in (wait, closed):
                        task.cancel()
                    await asyncio.gather(wait, closed, return_exceptions=True)
            await ws.wait_closed()
        except ConnectionClosed:
            pass
        finally:
            self.closes += 1
            self.elapsed.append(time.monotonic() - start)
            self.closed.set()

    @asynccontextmanager
    async def start(self, monkeypatch):
        original = t._ocr_pending

        def observed(row):
            pending = original(row)
            if pending:
                self.waited.set()
            return pending

        monkeypatch.setattr(t, "_ocr_pending", observed)
        async with serve(self.send, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            assert port not in (8769, 8770)
            self.transport = t.Transport(sdvx_port=port)
            self.service = LiveService(self.transport)
            if self.existing:
                async with connect(f"ws://127.0.0.1:{port}/api/v1?topics=play", proxy=None) as _other:
                    yield self.service
            else:
                yield self.service

    async def check_closed(self, count=1, ocr=1):
        await asyncio.wait_for(self.closed.wait(), 2)
        assert self.opens == self.closes == count
        assert self.ocr == ocr
        assert self.transport._active == 0
        assert all(elapsed < 2 for elapsed in self.elapsed)
        print(f"R1 {self.variant}: open={self.opens} close={self.closes} OCR={self.ocr} "
              f"seconds={[round(elapsed, 3) for elapsed in self.elapsed]}")


@pytest.mark.parametrize("variant", ["both", "normal_only", "ex_zero"])
def test_first_ocr_and_repeated_connection(monkeypatch, variant):
    async def run():
        source = Source(variant)
        # The same service and producer session see a fresh observation for
        # each new subscription, with advancing play and topic sequences.
        async with source.start(monkeypatch) as service:
            for i in range(4):
                view = (await service.call_live("get_current_play", "sdvx")).data
                assert view.freshness == "valid"
                assert view.scores.score == (None if variant == "ex_zero" else 9876543)
                assert view.scores.ex_score == {"both": 5432, "normal_only": None, "ex_zero": 0}[variant]
                await source.check_closed(i + 1, i + 1)
    asyncio.run(run())


@pytest.mark.parametrize("existing", [True, False])
def test_already_valid_skips_wait(monkeypatch, existing):
    async def run():
        source = Source("ex_zero", existing=existing, initially_valid=not existing)
        async with source.start(monkeypatch) as service:
            view = (await service.call_live("get_current_play", "sdvx")).data
            assert view.freshness == "valid" and view.scores.ex_score == 0
            await source.check_closed(ocr=0)
            assert source.other == int(existing)
            assert not source.waited.is_set()
    asyncio.run(run())


@pytest.mark.parametrize("variant", ["no_update", "screen", "capture", "other_play",
                                     "other_session", "disconnect", "cancel"])
def test_ocr_wait_interrupted(monkeypatch, variant):
    async def run():
        source = Source(variant)
        # Timeout remains the original budget, shortened only in this test;
        # prove eventual cleanup without spending the full second.
        monkeypatch.setattr(t, "_OBSERVE", 0.25)
        async with source.start(monkeypatch) as service:
            task = asyncio.create_task(service.call_live("get_current_play", "sdvx"))
            await asyncio.wait_for(source.waited.wait(), 2)
            if variant == "cancel":
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            else:
                view = (await task).data
                assert view.freshness != "valid"
                assert view.scores is None or (
                    view.scores.score is None and view.scores.ex_score is None
                    and not view.scores.score_valid and not view.scores.ex_score_valid)
            await source.check_closed(ocr=int(variant in ("other_play", "other_session")))
    asyncio.run(run())


@pytest.mark.parametrize("tool", ["get_status", "get_capabilities"])
def test_screen_queries_never_wait_ocr(monkeypatch, tool):
    async def run():
        source = Source("no_update")
        async with source.start(monkeypatch) as service:
            view = (await service.call_live(tool, "sdvx")).data
            assert view.real_connection == "observed"
            await source.check_closed(ocr=0)
            assert not source.waited.is_set()
    asyncio.run(run())
