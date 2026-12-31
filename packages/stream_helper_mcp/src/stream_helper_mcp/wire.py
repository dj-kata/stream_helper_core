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
        self._play_time = None
        self._active_screen = None
        self._resume_gap = None
        self._score_mark = None
        self._old_plays = set()
        self._ended = False
        self._result_screen = None
        self._blocked = False
        self._candidate = None

    def finish_play(self, valid):
        # Only the service knows the response-time wall/monotonic verdict.
        if valid and self._candidate is not None:
            self._active_screen = self._candidate
            self._ended = False
            self._resume_gap = None
        self._candidate = None

    def interrupt(self):
        self._candidate = self._resume_gap = self._active_screen = None

    def _adopt(self, key):
        if self._last_play != key:
            if self._last_play is not None:
                _require(len(self._old_plays) < 4096)
                self._old_plays.add(self._last_play)
            self._last_play = key
            self._play_time = None
            self._ended = self._blocked = False
            self._result_screen = self._active_screen = self._resume_gap = self._score_mark = None

    def _lineage(self, screen, s, groups, now_ms):
        # Only negative fences: no past value supplies missing evidence.
        play, p = groups["play"][-1] if "play" in groups else (None, None)
        ref = play.play_id if play else screen.play_id
        if self._resume_gap and s.mode == "play":
            gap_seq, gap_play, gap_time, _ = self._resume_gap
            # A missing notification isn't a witnessed departure. The
            # only allowed intermediate state is SDVX deferred recognition.
            for e, state in groups["screen"][:-1]:
                if not (state.capture_ready and state.mode == "play" and e.play_id is None
                        and e.sequence == gap_seq + 1 and screen.sequence == gap_seq + 2
                        and gap_time <= e.timestamp_ms <= screen.timestamp_ms):
                    self.interrupt()
                    return False
            for i, (e, data) in enumerate(groups.get("play", [])[:-1]):
                if e.play_id != ref or (not data.active and not (
                        i == 0 and len(groups["screen"]) == 2 and e.sequence == gap_play
                        and data.observed_at_ms is None and not data.score_valid
                        and not data.ex_score_valid)):
                    self.interrupt()
                    return False
            if any(d.status != "inactive" for _, d in groups.get("result", [])):
                self.interrupt()
                return False
        # A positive screen observation remains a negative ordering fence
        # even if play/result in this batch contradict it.
        anchor = None
        for visible, state in groups["screen"]:
            if state.mode != "play" or not state.capture_ready or not visible.play_id:
                continue
            key = _digest(visible.play_id)
            if key in self._old_plays:
                return False
            if key != self._last_play and self._play_time is not None and visible.timestamp_ms <= self._play_time:
                return False
            if now_ms is not None and visible.timestamp_ms > now_ms:
                return False
            self._adopt(key)
            self._play_time = max(visible.timestamp_ms, self._play_time or 0)
            anchor = key
        if anchor is not None and (not ref or _digest(ref) != anchor):
            return False
        if s.mode == "play" and screen.play_id is not None:
            if p is not None and screen.play_id != ref:
                return False
            ref = screen.play_id
        if ref:
            key = _digest(ref)
            if key in self._old_plays:
                return False
            prior = self._play_time
            # An unseen old ID can still contradict the last observed play.
            # A result carries no screen ID; its inactive play is the only
            # candidate for ordering, NOT the newer screen publication.
            evidence = [play.timestamp_ms] if play else []
            if s.mode == "play" and screen.play_id == ref:
                evidence.append(screen.timestamp_ms)
            if s.mode == "result":
                result, r = groups["result"][-1] if "result" in groups else (None, None)
                if result and r.status == "confirmed":
                    if result.play_id != ref:
                        return False
                    evidence.append(result.timestamp_ms)
            if prior is not None:
                if key != self._last_play and (not evidence or min(evidence) <= prior):
                    return False
                if key == self._last_play and s.mode == "result" and (
                        not evidence or min(evidence) < prior):
                    return False
            if key != self._last_play and now_ms is not None and any(t > now_ms for t in evidence):
                return False
            if s.mode == "result" and now_ms is not None and any(t > now_ms for t in evidence):
                return False
            self._adopt(key)
            if s.mode == "play" and screen.play_id == ref and s.capture_ready:
                clocks = [screen.timestamp_ms]
                if p and p.active:
                    clocks.append(play.timestamp_ms)
                if now_ms is not None:
                    clocks = [clock for clock in clocks if clock <= now_ms]
                if clocks:
                    self._play_time = max([*clocks, *([prior] if prior is not None else [])])
            elif self._play_time is None and evidence:
                self._play_time = min(evidence)
        if self._result_screen is not None and self._result_screen != screen.sequence:
            # Includes a display switch. Without atomic generation, rebinding
            # across possible exit/reentry is unsafe.
            self._blocked = True
        if s.mode == "result" and ref:
            self._result_screen = screen.sequence

        # SDVX can legitimately resume the same ID across short init gaps.
        # A full inactive sample, uninterrupted capture and one screen
        # sequence increment on departure and up to two on return are required; no older
        # score/time survives. IIDX doesn't get this exception.
        if self.game == "sdvx" and ref and s.mode == "init" and s.capture_ready and p and not p.active:
            active = self._active_screen
            if (not self._ended and active and screen.play_id is None
                    and screen.sequence == active[0] + 1 and play.sequence > active[2]
                    and screen.timestamp_ms >= active[1] and play.timestamp_ms >= active[1]
                    and play.timestamp_ms <= screen.timestamp_ms and p.observed_at_ms is None):
                self._resume_gap = (screen.sequence, play.sequence, screen.timestamp_ms, active[3])
            elif not self._resume_gap or self._resume_gap[:2] != (screen.sequence, play.sequence):
                self._resume_gap = None
        elif s.mode == "init" and s.capture_ready and p is None and self.game == "sdvx":
            if self._active_screen and screen.sequence != self._active_screen[0] + 1:
                self._active_screen = None
            if self._resume_gap and screen.sequence != self._resume_gap[0]:
                self._resume_gap = None
        elif s.mode != "play":
            self._resume_gap = None
            self._active_screen = None

        if p and ref and not p.active:
            self._ended = True
        if s.mode == "play" and self._ended:
            gap = self._resume_gap
            if (play and now_ms is not None and play.timestamp_ms > now_ms
                    and p.observed_at_ms is not None and p.observed_at_ms <= now_ms):
                return False
            can_resume = (self.game == "sdvx" and gap and s.capture_ready and
                          screen.play_id == ref and p and p.active
                          and screen.sequence - gap[0] in (1, 2) and play.sequence > gap[1]
                          and 0 <= screen.timestamp_ms - gap[2] < 2000
                          and play.timestamp_ms >= screen.timestamp_ms
                          and (p.score_valid or p.ex_score_valid)
                          and p.observed_at_ms is not None and p.observed_at_ms > gap[3]
                          and p.observed_at_ms >= gap[2]
                          and p.observed_at_ms <= play.timestamp_ms)
            if not can_resume:
                if (not s.capture_ready or not gap or screen.sequence - gap[0] not in (1, 2)
                        or not 0 <= screen.timestamp_ms - gap[2] < 2000):
                    self._resume_gap = None
                return False
            # Provisional only: do not clear the fence before finish_play.
        return s.mode != "result" or not self._blocked

    def _score_consistent(self, plays, now_ms):
        # One observation digest + time + sticky conflict bit. Neither a
        # re-publication nor replay of the original value can clear conflict.
        consistent = True
        for event, data in plays:
            if not data.active or not event.play_id or _digest(event.play_id) != self._last_play:
                continue
            observed = data.observed_at_ms
            if observed is None:
                continue
            # A future observation must reach FreshnessGuard for the sticky
            # timestamp-invalid fence, but may not poison this watermark.
            if now_ms is not None and observed > now_ms:
                continue
            fields = event.data
            keys = (("valid", "judge", "ex_score", "bp") if self.game == "iidx" else
                    ("valid", "score", "ex_score", "score_valid", "ex_score_valid", "score_display"))
            digest = _digest([fields[k] for k in keys])
            previous = self._score_mark
            if previous and observed < previous[0]:
                consistent = False
                continue
            if previous and observed == previous[0]:
                consistent = not previous[2] and digest == previous[1]
                if not consistent:
                    self._score_mark = (observed, previous[1], True)
            else:
                self._score_mark = (observed, digest, False)
                consistent = True
        return consistent

    def decode(self, frames: list[dict], tool: str, *, now_ms: int | None = None) -> Frame:
        try:
            self._candidate = None
            return self._decode(frames, tool, now_ms)
        except (KeyError, TypeError, ValueError, OverflowError):
            pass
        # Do not include validation errors (which can contain raw input).
        raise ValueError("INVALID_WIRE")

    def _decode(self, frames, tool, now_ms):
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
            self._play_time = self._active_screen = self._resume_gap = self._score_mark = None
            self._old_plays.clear()
            self._ended = self._blocked = False
        next_floor = self._floor.copy()
        for event, data in batch:
            history = groups[event.type]
            mark = event.sequence, _digest(event.model_dump())
            prior = next_floor.get(event.type)
            if prior:
                if not (mark[0] > prior[0] or mark == prior):
                    self._floor = next_floor
                    raise ValueError("INVALID_WIRE")
                if mark == prior and history:
                    continue
            next_floor[event.type] = mark
            history.append((event, data))
        if not all(groups.values()):
            self._floor = next_floor
            raise ValueError("INVALID_WIRE")
        screen, s = groups["screen"][-1]
        mode = "decide" if s.mode == "detect" else s.mode
        base = Frame(self.game, mode=mode, session=sid, generation=sid,
                     capture_ready=s.capture_ready, screen_only=screen_only,
                     layout=getattr(s, "layout", None))
        consistent = self._lineage(screen, s, groups, now_ms)
        if consistent:
            self._floor = next_floor
        else:
            # A contradictory old play/result must not supersede B's topic
            # floor, even if its outer sequence claims to be newer.
            self._floor["screen"] = next_floor["screen"]
        if screen_only:
            active = consistent and s.mode == "play" and screen.play_id is not None
            return replace(base, active=active, play_ref=screen.play_id if active else None)
        play, p = groups["play"][-1]
        # Internal timestamp only: Service rejects ineligible observations.
        base = replace(base, observed_ms=p.observed_at_ms)
        if not consistent:
            return replace(base, result_state="unavailable")
        if not self._score_consistent(groups["play"], now_ms):
            return base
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
        deferred = self._ended and self._resume_gap and len(groups["screen"]) == 2
        if not deferred and any(not old.capture_ready or old.mode != "play" or e.play_id != play.play_id
               for e, old in groups["screen"][:-1]):
            return base
        # Invalidated observations cannot be brought back inside this batch.
        for index, (prior, earlier) in enumerate(groups["play"][:-1]):
            if deferred and index == 0 and not earlier.active:
                continue  # exact inactive gap snapshot checked above
            if prior.play_id != play.play_id or not earlier.active:
                return base
            if observed is not None and earlier.observed_at_ms is not None:
                if earlier.observed_at_ms > observed or (
                        earlier.observed_at_ms == observed and earlier.score_view() != score):
                    return base
        if (self.game == "sdvx" and observed is not None and (p.score_valid or p.ex_score_valid)
                and (now_ms is None or observed <= now_ms)):
            self._candidate = (screen.sequence, screen.timestamp_ms, play.sequence, observed)
            if now_ms is None:
                # Standalone wire validation has no service clock. Record
                # the initial screen only; it cannot authorize a resume.
                if not self._ended:
                    self._active_screen = self._candidate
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
