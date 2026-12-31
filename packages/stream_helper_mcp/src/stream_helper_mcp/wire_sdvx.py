"""SDVX Live v1 data. Saved scores are not constrained by live visibility."""
from typing import Literal

from .domain import Chart, NonNegative, SDVXResult, SDVXScore, Short, Strict

Display = Literal["score", "ex_score"]


class Screen(Strict):
    mode: Literal["init", "select", "detect", "play", "result"]
    capture_ready: bool
    score_display: Display | None


class Music(Strict):
    title: Short
    difficulty: Literal["NOV", "ADV", "EXH", "MXM"]
    level: NonNegative | None
    source: Literal["select", "detect", "result", "fallback"]

    def chart(self):
        return Chart(title=self.title, style=None, difficulty=self.difficulty,
                     level=self.level, chart_id=None)

    def key(self):
        return (self.title, self.difficulty, self.level) if self.level is not None else None


class Select(Strict):
    music: Music | None


class Play(Strict):
    active: bool
    valid: bool
    music: Music | None
    observed_at_ms: int | None
    score_display: Display | None
    score: NonNegative | None
    ex_score: NonNegative | None
    score_valid: bool
    ex_score_valid: bool

    def score_view(self):
        if (self.valid != (self.score_valid and self.ex_score_valid)
                or self.score_valid != (self.score is not None)
                or self.ex_score_valid != (self.ex_score is not None)
                or self.score_valid and (self.score_display != "score" or self.score > 10_000_000)
                or self.ex_score_valid and self.score_display is None):
            raise ValueError("INVALID_WIRE")
        return SDVXScore(score=self.score, ex_score=self.ex_score, score_display=self.score_display,
                         score_valid=self.score_valid, ex_score_valid=self.ex_score_valid,
                         valid=self.valid)


class Previous(Strict):
    score: NonNegative | None
    ex_score: NonNegative | None
    lamp: Short | None

    def view(self):
        return SDVXResult(**self.model_dump(), grade=None)


class Result(Previous):
    status: Literal["inactive", "pending", "confirmed", "unavailable"]
    music: Music | None
    grade: Short | None
    score_display: Display | None
    previous: Previous | None
    updated: bool | None
    chart_changed: bool | None
    confirmation_sequence: NonNegative | None

    def view(self):
        return SDVXResult(score=self.score, ex_score=self.ex_score, lamp=self.lamp,
                          grade=self.grade, score_display=self.score_display, updated=self.updated)
