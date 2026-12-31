"""Strict read-only synthetic contract; no application/network dependencies."""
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
    score_display: Literal["score", "ex_score"]

class IIDXResult(Strict):
    ex_score: NonNegative | None
    bp: NonNegative | None
    lamp: Short | None

class SDVXResult(Strict):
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
