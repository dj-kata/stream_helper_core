"""Strict read-only contract; no application/network dependencies."""
from __future__ import annotations

from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field

Game = Literal["iidx", "sdvx"]
Selection = Literal["iidx", "sdvx", "all"]
Mode = Literal["init", "select", "option", "decide", "play", "result", "unknown"]
NonNegative = Annotated[int, Field(ge=0, le=2**31-1)]
Short = Annotated[str, Field(min_length=1, max_length=128)]
Time = Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")]

class Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", json_schema_serialization_defaults_required=True)

class GameInput(Strict):
    game: Game

class AllInput(Strict):
    game: Selection

class Chart(Strict):
    title: Short | None
    style: Literal["SP", "DP"] | None
    difficulty: Short | None
    level: NonNegative | None
    chart_id: Short | None

class Judge(Strict):
    pgreat: NonNegative | None
    great: NonNegative | None
    good: NonNegative | None
    bad: NonNegative | None
    poor: NonNegative | None
    cb: NonNegative | None = None

class IIDXScore(Strict):
    ex_score: NonNegative | None
    bp: NonNegative | None
    valid: bool
    judge: Judge | None

class SDVXScore(Strict):
    score: NonNegative | None
    score_valid: bool
    ex_score: NonNegative | None
    ex_score_valid: bool
    valid: bool
    score_display: Literal["score", "ex_score"] | None

class IIDXOption(Strict):
    arrange: Short | None = None
    assist: Short | None = None
    flip: Short | None = None
    gauge: Short | None = None
    battle: bool | None = None
    allscratch: bool | None = None
    regularspeed: bool | None = None

class IIDXResult(Strict):
    judge: Judge | None = None
    option: IIDXOption | None = None
    dead: bool | None = None
    ex_score: NonNegative | None
    bp: NonNegative | None
    lamp: Short | None

class SDVXResult(Strict):
    score_display: Short | None = None
    updated: bool | None = None
    score: NonNegative | None
    ex_score: NonNegative | None
    lamp: Short | None
    grade: Short | None

class StatusData(Strict):
    synthetic_available: bool
    reason: Literal["SYNTHETIC_GAME_UNAVAILABLE", "ADAPTER_FAILURE"] | None
    real_connection: Literal["not_attempted"] = "not_attempted"
    mode: Mode
    capture_ready: bool

class CapabilityData(Strict):
    synthetic_available: bool
    reason: Literal["SYNTHETIC_GAME_UNAVAILABLE", "ADAPTER_FAILURE"] | None
    real_connection: Literal["not_attempted"] = "not_attempted"
    implemented: list[Literal["get_status", "get_capabilities", "get_current_play", "get_current_result"]]
    available: list[Literal["get_status", "get_capabilities", "get_current_play", "get_current_result"]]
    unsupported: list[Literal["history", "query", "obs", "settings", "score_write"]]
    source: Literal["synthetic_fixture"] = "synthetic_fixture"

class PlayData(Strict):
    mode: Mode
    capture_ready: bool
    selected_chart: Chart | None
    music: Chart | None
    play_ref: Short | None
    active: bool
    option: Short | None
    scores: IIDXScore | SDVXScore | None
    score_observed_at: Time | None
    age_ms: NonNegative | None
    valid_for_ms: NonNegative | None
    freshness: Literal["valid", "expired", "unavailable", "timestamp_invalid"]
    certainty: Literal["synthetic_observation"] = "synthetic_observation"

class ResultData(Strict):
    result_status: Literal["confirmed", "pending", "inactive", "unavailable"]
    source: Literal["current_screen_observation"] = "current_screen_observation"
    certainty: Literal["synthetic_observed_non_atomic"] | None
    play_ref: Short | None
    target_result_ref: None = None
    music: Chart | None
    metrics: IIDXResult | SDVXResult | None
    previous: IIDXResult | SDVXResult | None
    previous_definition: Literal["saved_before_current_registration"] | None
    chart_changed: bool | None
    reason: Literal["RESULT_PENDING", "NOT_RESULT_SCREEN", "CURRENT_RESULT_AMBIGUOUS", "GAME_UNAVAILABLE"] | None

class Error(Strict):
    code: Literal["INVALID_INPUT", "ADAPTER_FAILURE", "UNKNOWN_TOOL"]

Warnings = list[Literal["SYNTHETIC_ONLY", "GAME_UNAVAILABLE", "NORMAL_SCORE_NOT_DISPLAYED", "SCORE_NOT_VALID",
                        "LIVE_SCORE_EXPIRED", "CLOCK_INVALID", "ADAPTER_FAILURE", "NO_HISTORY_FALLBACK", "NON_ATOMIC_LIVE"]]
Status = Literal["observed", "partial", "pending", "inactive", "unavailable", "error"]

class StatusRow(Strict):
    game: Game
    status: Status
    data: StatusData

class CapabilityRow(Strict):
    game: Game
    status: Status
    data: CapabilityData

class AllStatus(Strict):
    games: Annotated[list[StatusRow], Field(min_length=2, max_length=2)]

class AllCapabilities(Strict):
    games: Annotated[list[CapabilityRow], Field(min_length=2, max_length=2)]

class Envelope(Strict):
    tool_schema_version: Literal[1] = 1
    source_mode: Literal["synthetic"] = "synthetic"
    game: Selection
    ok: bool
    status: Status
    observed_at: Time
    warnings: Warnings
    error: Error | None = None

class StatusOutput(Envelope):
    data: StatusData | AllStatus | None

class CapabilityOutput(Envelope):
    data: CapabilityData | AllCapabilities | None

class PlayOutput(Envelope):
    game: Game
    data: PlayData | None

class ResultOutput(Envelope):
    game: Game
    data: ResultData | None

# Separate output contracts keep fixture-only assertions out of Live tools/list.
ToolName = Literal["get_status", "get_capabilities", "get_current_play", "get_current_result"]

class LiveConnection(Strict):
    real_connection: Literal["observed", "unavailable"]
    reason: Literal["LIVE_UNAVAILABLE", "LIVE_BUSY", "ADAPTER_FAILURE"] | None
    mode: Mode
    capture_ready: bool | None

class LiveCapabilityData(LiveConnection):
    source: Literal["live_ws_v1"] = "live_ws_v1"
    implemented: list[ToolName]
    available: list[ToolName]
    unconfirmed: list[ToolName]
    unsupported: list[Literal["history", "query", "obs", "settings", "score_write"]]

class LiveStatusRow(Strict):
    game: Game
    status: Status
    data: LiveConnection

class LiveCapabilityRow(Strict):
    game: Game
    status: Status
    data: LiveCapabilityData

class LiveAllStatus(Strict):
    games: Annotated[list[LiveStatusRow], Field(min_length=2, max_length=2)]

class LiveAllCapabilities(Strict):
    games: Annotated[list[LiveCapabilityRow], Field(min_length=2, max_length=2)]

class LivePlayData(PlayData):
    certainty: Literal["observed_non_atomic"] | None
    layout: Short | None

class LiveResultData(ResultData):
    certainty: Literal["observed_non_atomic"] | None
    previous_definition: Literal["saved_before_current_registration", "independent_best_metrics"] | None
    confirmation_sequence: Annotated[int, Field(ge=0)] | None

class LiveEnvelope(Envelope):
    source_mode: Literal["live"] = "live"
    warnings: list[Literal["UNAUTHENTICATED_LIVE", "NON_ATOMIC_LIVE", "GAME_UNAVAILABLE",
                           "NORMAL_SCORE_NOT_DISPLAYED", "SCORE_NOT_VALID", "LIVE_SCORE_EXPIRED",
                           "CLOCK_INVALID", "ADAPTER_FAILURE", "NO_HISTORY_FALLBACK"]]

class LiveStatusOutput(LiveEnvelope):
    data: LiveConnection | LiveAllStatus | None

class LiveCapabilityOutput(LiveEnvelope):
    data: LiveCapabilityData | LiveAllCapabilities | None

class LivePlayOutput(LiveEnvelope):
    game: Game
    data: LivePlayData | None

class LiveResultOutput(LiveEnvelope):
    game: Game
    data: LiveResultData | None
