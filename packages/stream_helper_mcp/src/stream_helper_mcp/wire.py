"""Live v1. One finite subscription per decode; only rejection fences survive."""
from dataclasses import replace
from hashlib import sha256
import json
from typing import Literal

from . import wire_iidx, wire_sdvx
from .adapter import Frame
from .domain import Short, Strict
from .freshness import MAX_TIMESTAMP_MS


class _Event(Strict):
    version: int
    type: Literal["screen", "select", "play", "result"]
    session_id: Short
    play_id: Short | None
    sequence: int
    timestamp_ms: int
    data: dict


def _require(condition):
    if not condition:
        raise ValueError("INVALID_WIRE")


def _digest(value):
    return sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).digest()


def _parse(raw, spec):
    event = _Event.model_validate(raw)
    _require(event.version == 1 and 0 < event.sequence < 2**63
             and 0 <= event.timestamp_ms <= MAX_TIMESTAMP_MS)
    model = {"screen": spec.Screen, "play": spec.Play, "select": spec.Select,
             "result": spec.Result}[event.type]
    data = model.model_validate(event.data)
    if event.type == "play":
        _require(data.observed_at_ms is None or 0 <= data.observed_at_ms <= MAX_TIMESTAMP_MS)
        data.score_view()
    if event.type == "select":
        _require(event.play_id is None)
    if event.type == "result":
        if data.status == "confirmed":
            _require(data.confirmation_sequence and data.confirmation_sequence <= event.sequence)
        else:
            _require(all(v is None for k, v in event.data.items() if k != "status"))
    return event, data


class Decoder:
    """Serialize per game. Never complete a missing topic from an earlier fetch."""
    def __init__(self, game):
        _require(game in ("iidx", "sdvx"))
        self.game = game
        self._spec = wire_iidx if game == "iidx" else wire_sdvx
        self._session = None
        self._retired = set()
        self._floor = {}
        self._confirmation = None
        self._last_play = None
        self._old_plays = set()
        self._ended = False
        self._result_screen = None
        self._blocked = False

    def _lineage(self, screen, s, groups):
        # Only negative fences: no values from a previous observation can
        # supply missing correlation evidence. An old ID cannot become the
        # newest play by replaying it with a higher topic sequence.
        if "play" in groups:
            play, p = groups["play"][-1]
            ref = play.play_id
        else:
            ref = screen.play_id
        if ref:
            key = _digest(ref)
            if key in self._old_plays:
                return False
            if self._last_play != key:
                if self._last_play is not None:
                    _require(len(self._old_plays) < 4096)
                    self._old_plays.add(self._last_play)
                self._last_play = key
                self._ended = self._blocked = False
                self._result_screen = None
        if self._result_screen is not None and self._result_screen != screen.sequence:
            # This includes a possible score-display switch. With no atomic
            # generation in v1 we cannot distinguish exit/re-entry safely.
            self._blocked = True
        if s.mode == "result" and ref:
            self._result_screen = screen.sequence
        if "play" in groups and ref and not p.active:
            self._ended = True
        if s.mode == "play" and self._ended:
            return False
        return s.mode != "result" or not self._blocked

    def decode(self, frames: list[dict], tool: str) -> Frame:
        try:
            return self._decode(frames, tool)
        except (KeyError, TypeError, ValueError, OverflowError):
            pass
        # Do not include validation errors (which can contain raw input).
        raise ValueError("INVALID_WIRE")

    def _decode(self, frames, tool):
        _require(0 < len(frames) <= 32)
        screen_only = tool in ("get_status", "get_capabilities")
        _require(screen_only or tool in ("get_current_play", "get_current_result"))
        topics = ("screen",) if screen_only else ("screen", "select", "play", "result")
        groups = {topic: [] for topic in topics}
        batch = [_parse(raw, self._spec) for raw in frames]
        sid = batch[0][0].session_id
        _require(sid not in self._retired and all(e.session_id == sid for e, _ in batch))
        if sid != self._session:
            if self._session is not None:
                _require(len(self._retired) < 256)
                self._retired.add(self._session)
            self._session, self._floor, self._confirmation = sid, {}, None
            self._last_play = self._result_screen = None
            self._old_plays.clear()
            self._ended = self._blocked = False
        for event, data in batch:
            history = groups[event.type]
            mark = event.sequence, _digest(event.model_dump())
            prior = self._floor.get(event.type)
            if prior:
                _require(mark[0] > prior[0] or mark == prior)
                if mark == prior and history:
                    continue
            # Keep even the high-water mark of an incomplete observation.
            self._floor[event.type] = mark
            history.append((event, data))
        _require(all(groups.values()))
        screen, s = groups["screen"][-1]
        mode = "decide" if s.mode == "detect" else s.mode
        base = Frame(self.game, mode=mode, session=sid, generation=sid,
                     capture_ready=s.capture_ready, screen_only=screen_only,
                     layout=getattr(s, "layout", None))
        consistent = self._lineage(screen, s, groups)
        if screen_only:
            active = consistent and s.mode == "play" and screen.play_id is not None
            return replace(base, active=active, play_ref=screen.play_id if active else None)
        play, p = groups["play"][-1]
        # Internal timestamp only: Service rejects ineligible observations.
        base = replace(base, observed_ms=p.observed_at_ms)
        if not consistent:
            return replace(base, result_state="unavailable")
        selection = groups["select"][-1][1].music
        if s.mode == "result":
            return self._result(base, groups)
        if s.mode in ("select", "detect") and selection and not p.active and s.capture_ready:
            if selection.source == s.mode and len(groups["screen"]) == 1:
                return replace(base, chart=selection.chart())
        if (s.mode != "play" or not p.active or not play.play_id
                or play.play_id != screen.play_id or not s.capture_ready
                or getattr(p, "layout", None) != base.layout):
            return base
        score = p.score_view()
        observed = p.observed_at_ms
        if any(not old.capture_ready or old.mode != "play" or e.play_id != play.play_id
               for e, old in groups["screen"][:-1]):
            return base
        # Invalidated observations cannot be brought back inside this batch.
        for prior, earlier in groups["play"][:-1]:
            if prior.play_id != play.play_id or not earlier.active:
                return base
            if observed is not None and earlier.observed_at_ms is not None:
                if earlier.observed_at_ms > observed or (
                        earlier.observed_at_ms == observed and earlier.score_view() != score):
                    return base
        return replace(base, play_ref=play.play_id, active=True, observed_ms=observed,
                       chart=p.music.chart() if p.music else None, scores=score)

    def _result(self, base, groups):
        screen, s = groups["screen"][-1]
        play, p = groups["play"][-1]
        result, r = groups["result"][-1]
        ambiguous = replace(base, result_state="unavailable")
        if not s.capture_ready or p.active or screen.play_id is not None:
            return ambiguous
        if r.status == "pending":
            return replace(base, result_state="pending")
        if (r.status != "confirmed" or not r.music or not play.play_id or play.play_id != result.play_id
                or play.timestamp_ms > min(screen.timestamp_ms, result.timestamp_ms)
                or any(d.music is not None for _, d in groups["select"])):
            return ambiguous
        # Stable result or observed direct play -> result only. No evidence
        # crosses a capture gap, retry, exit/re-entry or conflicting event.
        screens = groups["screen"]
        if len(screens) > 1:
            if len(screens) != 2:
                return ambiguous
            prior, mode = screens[0]
            if (mode.mode != "play" or not mode.capture_ready or prior.play_id != play.play_id
                    or prior.sequence + 1 != screen.sequence):
                return ambiguous
        if any(e.play_id != play.play_id for e, _ in groups["play"]):
            return ambiguous
        if any(not earlier.active for _, earlier in groups["play"][:-1]):
            return ambiguous
        for earlier, state in groups["result"][:-1]:
            if state.status == "inactive" and len(screens) == 2 and earlier.play_id is None:
                continue
            if earlier.play_id != result.play_id or not (state.status == "pending" or state == r):
                return ambiguous
        if p.music and r.music:
            before, after = p.music.key(), r.music.key()
            if before and after and (before != after) != r.chart_changed:
                return ambiguous
        # Never promote an older confirmation to a fresh save on a new
        # outer sequence. There is no event counter or stored result cache.
        identity = r.confirmation_sequence, _digest(result.play_id), _digest(result.data)
        if self._confirmation and identity != self._confirmation:
            if identity[0] <= self._confirmation[0] or identity[1] == self._confirmation[1]:
                return ambiguous
        self._confirmation = identity
        return replace(base, live_correlated=True, result_state="confirmed",
                       chart=r.music.chart() if r.music else None, chart_changed=r.chart_changed,
                       evidence_play_ref=play.play_id, evidence_session=play.session_id,
                       evidence_generation=base.generation, result_play_ref=result.play_id,
                       result_session=result.session_id, result_generation=base.generation,
                       confirmation_sequence=r.confirmation_sequence, result=r.view(),
                       previous=r.previous.view() if r.previous else None)
