"""IIDX Live v1 data only. No reconstruction from totals or previous play."""
from typing import Literal

from .domain import Chart, IIDXOption, IIDXResult, IIDXScore, Judge, NonNegative, Short, Strict


class Screen(Strict):
    mode: Literal["init", "select", "option", "play", "result"]
    capture_ready: bool
    layout: Short | None


class Music(Strict):
    title: Short
    style: Literal["SP", "DP"]
    difficulty: Short
    level: NonNegative | None
    notes: NonNegative | None
    source: Literal["select", "result"]

    def chart(self):
        return Chart(title=self.title, style=self.style, difficulty=self.difficulty,
                     level=self.level, chart_id=None)

    def key(self):
        return self.title, self.style, self.difficulty


class Select(Strict):
    music: Music | None


class Counts(Strict):
    pg: NonNegative
    gr: NonNegative
    gd: NonNegative
    bd: NonNegative
    pr: NonNegative
    cb: NonNegative

    def view(self):
        return Judge(pgreat=self.pg, great=self.gr, good=self.gd, bad=self.bd,
                     poor=self.pr, cb=self.cb)


class Play(Strict):
    active: bool
    valid: bool
    layout: Short | None
    music: Music | None
    observed_at_ms: int | None
    judge: Counts | None
    ex_score: NonNegative | None
    bp: NonNegative | None

    def score_view(self):
        if not self.valid:
            # Failed capture and inactive frames may still contain old counts.
            return IIDXScore(ex_score=None, bp=None, valid=False, judge=None)
        if None in (self.ex_score, self.bp, self.judge):
            raise ValueError("INVALID_WIRE")
        return IIDXScore(ex_score=self.ex_score, bp=self.bp, valid=True, judge=self.judge.view())


class Previous(Strict):
    ex_score: NonNegative | None
    bp: NonNegative | None
    lamp: Short | None

    def view(self):
        return IIDXResult(**self.model_dump())


class Option(Strict):
    arrange: Short | None
    battle: bool | None
    gauge: Short | None
    assist: Short | None
    flip: Short | None
    allscratch: bool | None
    regularspeed: bool | None


class Result(Previous):
    status: Literal["inactive", "pending", "confirmed", "unavailable"]
    music: Music | None
    judge: Counts | None
    option: Option | None
    dead: bool | None
    previous: Previous | None
    chart_changed: bool | None
    confirmation_sequence: NonNegative | None

    def view(self):
        return IIDXResult(ex_score=self.ex_score, bp=self.bp, lamp=self.lamp,
                          dead=self.dead, judge=self.judge.view() if self.judge else None,
                          option=IIDXOption(**self.option.model_dump()) if self.option else None)
