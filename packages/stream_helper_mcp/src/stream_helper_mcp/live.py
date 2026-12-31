"""Request-scoped asynchronous observation. No subscription between calls."""
import asyncio
from dataclasses import replace

from .adapter import Frame
from .freshness import system_clock
from .service import Service
from .wire import Decoder


class LiveService:
    live = True

    def __init__(self, transport, clock=system_clock):
        self.transport = transport
        self.clock = clock
        self._decoder = {g: Decoder(g) for g in ("iidx", "sdvx")}
        self._service = Service(self, clock, live=True)
        self._busy = set()
        self._frames = {}

    def observe(self, game):
        # Only populated during synchronous validation; never an observation cache.
        return self._frames[game]

    async def _read(self, game, tool):
        samples = []
        try:
            rows = await self.transport.fetch(game, tool, on_play=lambda: samples.append(self.clock()))
            frame = self._decoder[game].decode(
                rows, tool, now_ms=self.clock().wall_ms
            )
            # A subscription may start with a blank even when the last
            # call had a valid score. Waiting for OCR must not hide that
            # gap from the guard or permit replaying that last sample.
            if game == "sdvx" and any(
                row["type"] == "play" and not row["data"]["score_valid"]
                and not row["data"]["ex_score_valid"] for row in rows
            ):
                self._service.guard.invalidate(game)
            # Repeated publications with the same observation must not move
            # its monotonic anchor forward. Bracket the first matching receipt.
            if frame.observed_ms is not None:
                plays = (row for row in rows if row["type"] == "play")
                received = next(sample for row, sample in zip(plays, samples)
                                if row["data"].get("observed_at_ms") == frame.observed_ms)
                frame = replace(frame, received=received)
            return frame
        except Exception:
            self._decoder[game].interrupt()
            self._service.guard.invalidate(game)
            return Frame(game, available=False, mode="unknown", session="", generation="")

    async def call_live(self, tool, game):
        games = ("iidx", "sdvx") if game == "all" else (game,)
        # Acquire before yielding. Never enqueue stale reads or let a second
        # observation for the same game overtake a pending one.
        owned = tuple(g for g in games if g not in self._busy)
        if not owned:
            raise LiveBusy()
        self._busy.update(owned)
        try:
            async with asyncio.timeout(5):
                async with asyncio.TaskGroup() as group:
                    tasks = {g: group.create_task(self._read(g, tool)) for g in owned}
            # No await between publishing frames, constructing the validated
            # response, and destroying the frames. Only fences survive.
            self._frames = {g: task.result() for g, task in tasks.items()}
            for g in games:
                if g not in tasks:
                    self._frames[g] = Frame(g, available=False, mode="unknown", session="", generation="", reason="LIVE_BUSY")
            response = self._service.call(tool, game)
            if game == "sdvx" and tool == "get_current_play":
                self._decoder[game].finish_play(response.data.freshness == "valid")
            return response
        except BaseException:
            for g in owned:
                self._decoder[g].interrupt()
                self._service.guard.invalidate(g)
            raise
        finally:
            self._frames.clear()
            self._busy.difference_update(owned)


class LiveBusy(Exception):
    """Fixed diagnostic for a conflicting observation."""
