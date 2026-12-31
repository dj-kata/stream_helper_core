"""Shared observation frame and explicit synthetic adapter. An adapter supplies observations, not MCP responses."""
from dataclasses import dataclass, replace
from typing import Protocol

from .domain import Chart, Game, Mode, IIDXScore, SDVXScore, Judge, IIDXResult, SDVXResult
from .freshness import Sample

@dataclass(frozen=True)
class Frame:
    game: Game
    available: bool = True
    mode: Mode = "init"
    capture_ready: bool = False
    session: str = "synthetic-session"
    generation: str = "synthetic-generation"
    play_ref: str | None = None
    active: bool = False
    chart: Chart | None = None
    option: str | None = None
    observed_ms: int | None = None
    scores: IIDXScore | SDVXScore | None = None
    # Independent correlation evidence (not title equality or screen.play_id).
    evidence_play_ref: str | None = None
    evidence_session: str | None = None
    evidence_generation: str | None = None
    evidence_chart_id: str | None = None
    result_play_ref: str | None = None
    result_session: str | None = None
    result_generation: str | None = None
    result_chart_id: str | None = None
    result_state: str = "inactive"
    result: IIDXResult | SDVXResult | None = None
    previous: IIDXResult | SDVXResult | None = None
    reason: str | None = None
    screen_only: bool = False
    received: Sample | None = None
    live_correlated: bool = False
    chart_changed: bool | None = None
    confirmation_sequence: int | None = None
    layout: str | None = None

class Adapter(Protocol):
    def observe(self, game: Game) -> Frame: ...

def chart(game: Game, dp: bool = False, unknown: bool = False) -> Chart:
    return Chart(title=None if unknown else ("架空IIDX・星" if game=="iidx" else "架空SDVX・雪"),
                 style=("DP" if dp else "SP") if game=="iidx" else None,
                 difficulty=None if unknown else ("ANOTHER" if game=="iidx" else "MXM"),
                 level=None if unknown else (12 if game=="iidx" else 18),
                 chart_id=None if unknown else ("fixture-iidx-dp" if dp else f"fixture-{game}"))

def iidx_score(zero=False, valid=True) -> IIDXScore:
    return IIDXScore(ex_score=(0 if zero else 2165) if valid else None,
                     bp=(0 if zero else 11) if valid else None, valid=valid,
                     judge=Judge(pgreat=0 if zero else 1020,great=0 if zero else 125,
                                 good=0 if zero else 4,bad=0 if zero else 5,poor=0 if zero else 6) if valid else None)

def sdvx_score(*, mode="score", normal=True, ex=True, zero=False) -> SDVXScore:
    normal = normal and mode != "ex_score"
    return SDVXScore(score=8765432 if normal else None,score_valid=normal,
                     ex_score=(0 if zero else 4321) if ex else None,ex_score_valid=ex,
                     valid=normal and ex,score_display=mode)

# All names are fixed enum-like CLI choices; no path, URL or external input.
FIXTURES = (
    "initial", "both-unavailable", "iidx-only", "sdvx-only", "both-play",
    "iidx-select", "iidx-option", "iidx-sp-play", "iidx-dp-play", "iidx-hyper-play", "iidx-zero",
    "iidx-invalid", "iidx-expired", "iidx-result", "iidx-result-null",
    "iidx-result-no-update", "iidx-pending", "iidx-delayed", "iidx-retry",
    "iidx-ended", "iidx-capture-lost", "iidx-session-change", "iidx-generation-change",
    "sdvx-select", "sdvx-decide", "sdvx-normal-play", "sdvx-ex-play",
    "sdvx-normal-invalid", "sdvx-ex-invalid", "sdvx-invalid", "sdvx-expired",
    "sdvx-unknown-chart", "sdvx-calibration-insufficient", "sdvx-result",
    "sdvx-pending", "sdvx-delayed", "sdvx-retry", "sdvx-ended", "sdvx-capture-lost",
    "sdvx-session-change", "sdvx-generation-change", "adapter-error", "iidx-adapter-error", "sdvx-adapter-error",
)

class SyntheticAdapter:
    def __init__(self, fixture: str, clock):
        if fixture not in FIXTURES:
            raise ValueError("INVALID_FIXTURE")
        self.fixture = fixture
        self.clock = clock

    def observe(self, game: Game) -> Frame:
        scenario = self.fixture
        if scenario in ("adapter-error",f"{game}-adapter-error"):
            raise ValueError("SYNTHETIC_ADAPTER_FAILURE")
        if scenario == "both-unavailable" or (scenario == "iidx-only" and game=="sdvx") or (scenario=="sdvx-only" and game=="iidx"):
            return Frame(game, available=False,mode="unknown")
        if scenario in ("both-play", f"{game}-only"):
            scenario = f"{game}-sp-play" if game=="iidx" else "sdvx-normal-play"
        if not scenario.startswith(game+"-"):
            return Frame(game)
        variant = scenario[len(game)+1:]
        dp = variant in ("dp-play", "result", "result-null", "result-no-update")
        base = Frame(game,mode="select",capture_ready=True,chart=chart(game,dp,variant=="unknown-chart"))
        if game=="iidx" and variant=="hyper-play":
            base=replace(base,chart=base.chart.model_copy(update={"difficulty":"HYPER","level":10,"chart_id":"fixture-iidx-hyper"}))
        if variant in ("select","option","decide","ended"):
            return replace(base,mode=variant if variant!="ended" else "select")
        if variant == "capture-lost":
            return replace(base,capture_ready=False,mode="unknown")
        if variant in ("result","result-null","result-no-update","pending","delayed","session-change","generation-change"):
            r = (IIDXResult(ex_score=3270,bp=18,lamp="hard") if game=="iidx" else
                 SDVXResult(score=9890000,ex_score=5000,lamp="clear",grade="AAA+"))
            p = (IIDXResult(ex_score=3200,bp=22,lamp="clear") if game=="iidx" else
                 SDVXResult(score=9800000,ex_score=4900,lamp="clear",grade="AAA"))
            if variant=="result-null":
                r=IIDXResult(ex_score=None,bp=None,lamp=None)
            if variant=="result-no-update":
                p=IIDXResult(ex_score=3320,bp=15,lamp="hard")
            return replace(base,mode="result",play_ref=None,active=False,
                           evidence_play_ref="fixture-play-current",evidence_session=base.session,
                           evidence_generation=base.generation,evidence_chart_id=base.chart.chart_id,
                           result_play_ref="fixture-play-older" if variant=="delayed" else "fixture-play-current",
                           result_session="old-session" if variant=="session-change" else base.session,
                           result_generation="old-generation" if variant=="generation-change" else base.generation,
                           result_chart_id=base.chart.chart_id,
                           result_state="pending" if variant=="pending" else "confirmed", result=r, previous=p)
        # During play no historic result is surfaced. Retry explicitly identifies new play.
        if game=="iidx":
            scores = iidx_score(zero=variant=="zero",valid=variant!="invalid")
        else:
            scores = sdvx_score(mode="ex_score" if variant=="ex-play" else "score",
                               normal=variant not in ("normal-invalid","invalid","calibration-insufficient"),
                               ex=variant not in ("ex-invalid","invalid","calibration-insufficient"),
                               zero=variant=="ex-play")
        # Interactive fixtures model fresh source samples on each call; exact
        # repeated/expired observations are injected directly in deterministic tests.
        now: Sample = self.clock()
        at = now.wall_ms-(5000 if game=="iidx" else 1000) if variant=="expired" else now.wall_ms
        # The real SDVX publisher has no live score observation time when
        # neither score could be recognized. Zero is still a valid value.
        if game=="sdvx" and not (scores.score_valid or scores.ex_score_valid):
            at = None
        return replace(base,mode="play",active=True,play_ref="fixture-play-retry" if variant=="retry" else "fixture-play-current",
                       option="RANDOM" if game=="iidx" and variant=="dp-play" else None,
                       observed_ms=at,scores=scores)
