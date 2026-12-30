"""Tool service maps synthetic observations into strict, public read views."""
from datetime import datetime, timezone
from dataclasses import replace
from .adapter import Adapter, Frame
from .domain import *
from .freshness import FreshnessGuard, Observation, system_clock

TOOL_NAMES = ("get_status","get_capabilities","get_current_play","get_current_result")
UNSUPPORTED = ["history","query","obs","settings","score_write"]

def utc_ms(value: int) -> str:
    # Integer conversion avoids float rounding at TTL boundaries.
    seconds, millis = divmod(value,1000)
    return datetime.fromtimestamp(seconds, timezone.utc).replace(microsecond=millis*1000).isoformat(timespec="milliseconds").replace("+00:00","Z")

def _normalize_sdvx(scores: SDVXScore) -> SDVXScore:
    # SDVX's individual validity flags govern visibility; aggregate validity is
    # the conjunction, never a reason to discard a usable individual value.
    normal = scores.score_display=="score" and scores.score_valid and scores.score is not None
    ex = scores.ex_score_valid and scores.ex_score is not None
    return SDVXScore(score=scores.score if normal else None,score_valid=normal,
                     ex_score=scores.ex_score if ex else None,ex_score_valid=ex,
                     valid=normal and ex,score_display=scores.score_display)

def _sdvx_missing(scores) -> bool:
    return isinstance(scores,SDVXScore) and not (scores.score_valid or scores.ex_score_valid)

class Service:
    def __init__(self, adapter: Adapter, clock=system_clock):
        self.adapter = adapter
        self.clock = clock
        self.guard = FreshnessGuard(clock)
        self._context = {}

    def _frame(self, game):
        try:
            frame = self.adapter.observe(game)
            if not isinstance(frame, Frame) or frame.game != game:
                raise ValueError("ADAPTER_GAME_MISMATCH")
        except Exception:
            self.guard.invalidate(game)
            raise
        if game=="sdvx" and isinstance(frame.scores,SDVXScore):
            frame=replace(frame,scores=_normalize_sdvx(frame.scores))
        context = (frame.session, frame.generation, frame.play_ref)
        if self._context.get(game) not in (None, context):
            self.guard.invalidate(game)
        if (not (frame.available and frame.capture_ready and frame.active and frame.mode=="play")
                or (game=="sdvx" and _sdvx_missing(frame.scores))):
            # A no-score SDVX frame is an ineligible live-score observation,
            # even if found by status/capabilities rather than current_play.
            # Preserve the original timestamp for the obsolete-evidence fence.
            self.guard.reject_ineligible(Observation((game,frame.session,frame.generation,frame.play_ref or ""),frame.observed_ms))
        self._context[game] = context
        return frame

    def _common(self, game, status, warnings=(), *, sample=None, **kw):
        # The observation timestamp is the tool generation time, not an app claim.
        return dict(game=game,ok=status!="error",status=status,observed_at=utc_ms((self.clock() if sample is None else sample).wall_ms),
                    warnings=["SYNTHETIC_ONLY",*warnings],**kw)

    def status(self, game):
        games=("iidx","sdvx") if game=="all" else (game,)
        rows=[]
        failures=0
        for target in games:
            try:
                f=self._frame(target)
                reason=None if f.available else "SYNTHETIC_GAME_UNAVAILABLE"
            except Exception:
                if game!="all":
                    raise
                failures+=1
                f=Frame(target,available=False,mode="unknown")
                reason="ADAPTER_FAILURE"
            rows.append(StatusRow(game=target,status="observed" if f.available else "unavailable",
                                  data=StatusData(synthetic_available=f.available,reason=reason,mode=f.mode,capture_ready=f.capture_ready)))
        if failures==len(rows):
            raise ValueError("ADAPTER_FAILURE")
        count=sum(r.status=="observed" for r in rows)
        status="observed" if count==len(rows) else "partial" if count else "unavailable"
        return StatusOutput(**self._common(game,status,(["GAME_UNAVAILABLE"] if count!=len(rows) else [])+(["ADAPTER_FAILURE"] if failures else []),
                                           data=AllStatus(games=rows) if game=="all" else rows[0].data))

    def capabilities(self,game):
        games=("iidx","sdvx") if game=="all" else (game,)
        rows=[]
        failures=0
        for target in games:
            try:
                f=self._frame(target)
                reason=None if f.available else "SYNTHETIC_GAME_UNAVAILABLE"
            except Exception:
                if game!="all":
                    raise
                failures+=1
                f=Frame(target,available=False,mode="unknown")
                reason="ADAPTER_FAILURE"
            rows.append(CapabilityRow(game=target,status="observed" if f.available else "unavailable",
                                      data=CapabilityData(synthetic_available=f.available,reason=reason,implemented=list(TOOL_NAMES),
                                                          available=list(TOOL_NAMES) if f.available else [],unsupported=UNSUPPORTED)))
        if failures==len(rows):
            raise ValueError("ADAPTER_FAILURE")
        count=sum(r.status=="observed" for r in rows)
        status="observed" if count==len(rows) else "partial" if count else "unavailable"
        return CapabilityOutput(**self._common(game,status,(["GAME_UNAVAILABLE"] if count!=len(rows) else [])+(["ADAPTER_FAILURE"] if failures else []),
                                               data=AllCapabilities(games=rows) if game=="all" else rows[0].data))

    def current_play(self,game):
        f=self._frame(game)
        eligible=f.available and f.capture_ready and f.active and f.mode=="play" and bool(f.play_ref)
        obs=Observation((game,f.session,f.generation,f.play_ref or ""),f.observed_ms)
        score_available=not (game=="sdvx" and _sdvx_missing(f.scores))
        score_eligible=eligible and score_available
        fresh=self.guard.receive(obs,eligible=score_eligible)
        scores=None
        warnings=[]
        generation_sample=self.clock()
        if eligible:
            if game=="iidx" and not isinstance(f.scores,IIDXScore) or game=="sdvx" and not isinstance(f.scores,SDVXScore):
                raise ValueError("ADAPTER_SCORE_MISMATCH")
            scores=f.scores
            # Immediately before constructing the actual view, recheck the original
            # observation, not arrival time; no await or external work follows.
            if fresh.state=="valid":
                fresh=self.guard.evaluate(obs,eligible=score_eligible,sample=generation_sample)
            if not score_available:
                # The screen can be present and active while all live-score
                # recognition fails. This is neither a timestamp error nor a
                # previously valid observation that has expired.
                warnings.append("SCORE_NOT_VALID")
                if scores.score_display=="ex_score":
                    warnings.append("NORMAL_SCORE_NOT_DISPLAYED")
            elif fresh.state!="valid":
                warnings.append("LIVE_SCORE_EXPIRED" if fresh.state=="expired" else "CLOCK_INVALID")
                if fresh.state=="expired":
                    scores=(IIDXScore(ex_score=None,bp=None,valid=False,judge=None) if game=="iidx" else
                            SDVXScore(score=None,score_valid=False,ex_score=None,ex_score_valid=False,
                                      valid=False,score_display=scores.score_display))
                else:
                    scores=None
            elif isinstance(scores,SDVXScore):
                if scores.score_display=="ex_score":
                    warnings.append("NORMAL_SCORE_NOT_DISPLAYED")
            elif not scores.valid:
                scores=IIDXScore(ex_score=None,bp=None,valid=False,judge=None)
                warnings.append("SCORE_NOT_VALID")
        if not f.available:
            warnings.append("GAME_UNAVAILABLE")
        at=utc_ms(f.observed_ms) if eligible and fresh.state in ("valid","expired") and f.observed_ms is not None else None
        data=PlayData(mode=f.mode,capture_ready=f.capture_ready,selected_chart=f.chart if f.available and f.capture_ready and f.mode in ("select","option","decide") else None,
                      music=f.chart if eligible else None,
                      play_ref=f.play_ref if eligible else None,active=bool(eligible),option=f.option if eligible else None,
                      scores=scores,score_observed_at=at,age_ms=fresh.age_ms,valid_for_ms=fresh.valid_for_ms,freshness=fresh.state)
        status="observed" if f.available and f.capture_ready else "unavailable"
        return PlayOutput(**self._common(game,status,warnings,sample=generation_sample,data=data))

    def current_result(self,game):
        f=self._frame(game)
        reason="CURRENT_RESULT_AMBIGUOUS"
        state="unavailable"
        if not f.available:
            reason="GAME_UNAVAILABLE"
        elif not f.capture_ready:
            pass
        elif f.mode != "result":
            state,reason="inactive","NOT_RESULT_SCREEN"
        elif not f.active and f.result_state=="pending":
            state,reason="pending","RESULT_PENDING"
        elif (not f.active and f.result_state=="confirmed" and f.evidence_play_ref
              and f.evidence_play_ref==f.result_play_ref and f.evidence_session==f.result_session==f.session
              and f.evidence_generation==f.result_generation==f.generation
              and f.chart is not None and f.chart.chart_id is not None
              and f.evidence_chart_id==f.result_chart_id==f.chart.chart_id and
              ((game=="iidx" and isinstance(f.result,IIDXResult) and (f.previous is None or isinstance(f.previous,IIDXResult))) or
               (game=="sdvx" and isinstance(f.result,SDVXResult) and (f.previous is None or isinstance(f.previous,SDVXResult))))):
            state,reason="confirmed",None
        confirmed=state=="confirmed"
        data=ResultData(result_status=state,certainty="synthetic_observed_non_atomic" if confirmed else None,
                        play_ref=f.result_play_ref if confirmed else None, music=f.chart if confirmed else None,
                        metrics=f.result if confirmed else None,previous=f.previous if confirmed else None,
                        previous_definition="saved_before_current_registration" if confirmed and f.previous else None,
                        chart_changed=False if confirmed else None, reason=reason)
        return ResultOutput(**self._common(game,"observed" if confirmed else state,
                                             ["NON_ATOMIC_LIVE"] if confirmed else ["NO_HISTORY_FALLBACK"],data=data))

    def call(self,name,game):
        return {"get_status":self.status,"get_capabilities":self.capabilities,
                "get_current_play":self.current_play,"get_current_result":self.current_result}[name](game)
