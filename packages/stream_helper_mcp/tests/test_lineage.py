"""M1b R2–R4: negative fences survive finite subscriptions, not cached values."""
from copy import deepcopy

import pytest

from live_samples import samples
from stream_helper_mcp.wire import Decoder

PLAY = "get_current_play"
RESULT = "get_current_result"


def play(game, ref, t, sequence=4):
    rows = samples(game, "play", t)
    for n in (0, 2):
        rows[n].update(play_id=ref, sequence=sequence)
    return rows


def result(game, ref, t, sequence=4):
    rows = samples(game, "confirmed", t)
    rows[0]["sequence"] = sequence
    rows[2].update(play_id=ref, sequence=sequence)
    rows[3].update(play_id=ref, sequence=sequence)
    return rows


@pytest.mark.parametrize("game", ["iidx", "sdvx"])
@pytest.mark.parametrize("screen_tool", ["get_status", "get_capabilities"])
@pytest.mark.parametrize("delta", [-2000, 0])
def test_r2_unseen_stale_result_does_not_retire_new_play(game, screen_tool, delta):
    d = Decoder(game)
    b = play(game, "B", 4000, 3)
    assert d.decode(b[:1], screen_tool).active
    a = result(game, "A", 5000, 4)
    a[2]["timestamp_ms"] = 4000 + delta
    a[3]["timestamp_ms"] = 4000 + delta
    for _ in range(2):
        f = d.decode(a, RESULT)
        assert f.result_state == "unavailable" and f.result is f.previous is None
    # Rejecting A did not retire B or advance its play/result sequence.
    correct = result(game, "B", 5000, 4)
    f = d.decode(correct, RESULT)
    assert f.live_correlated and f.evidence_play_ref == f.result_play_ref == "B"
    assert f.result is not None


@pytest.mark.parametrize("game", ["iidx", "sdvx"])
def test_r2_unseen_newer_play_result_possible(game):
    d = Decoder(game)
    d.decode(play(game, "B", 1000, 3)[:1], "get_status")
    f = d.decode(result(game, "C", 2000, 4), RESULT)
    assert f.live_correlated and f.result_play_ref == "C"


@pytest.mark.parametrize("game", ["iidx", "sdvx"])
def test_r2_same_play_old_result(game):
    d = Decoder(game)
    d.decode(play(game, "B", 1000, 3)[:1], "get_status")
    rows = result(game, "B", 2000, 4)
    rows[2]["timestamp_ms"] = 999
    rows[3]["timestamp_ms"] = 999
    f = d.decode(rows, RESULT)
    assert f.result_state == "unavailable" and f.result is None


def resume(game="sdvx", *, screen_delta=1, gap_ms=500):
    start = play(game, "B", 1000)
    gap = samples(game, "inactive", 1100)
    end = play(game, "B", 1100 + gap_ms, 10)
    # Preserve unchanged select and result topic snapshots.
    for rows in (gap, end):
        rows[1], rows[3] = start[1], start[3]
    gap[0]["sequence"] = 5
    gap[2].update(play_id="B", sequence=6)
    end[0]["sequence"] = 5 + screen_delta
    return start, gap, end


@pytest.mark.parametrize("screen_delta", [1, 2])
def test_r3_short_init_resume(screen_delta):
    d = Decoder("sdvx")
    start, gap, end = resume(screen_delta=screen_delta)
    assert d.decode(start, PLAY).active
    assert not d.decode(gap, PLAY).active
    f = d.decode(end, PLAY)
    assert f.active and f.observed_ms > start[2]["data"]["observed_at_ms"]


@pytest.mark.parametrize("case", ["iidx", "long", "skipped_screen", "old", "equal",
                                  "no_score", "capture_lost", "gap_capture_lost",
                                  "gap_unobserved", "other_screen", "same_sequence"])
def test_r3_resume_requires_positive_evidence(case):
    game = "iidx" if case == "iidx" else "sdvx"
    start, gap, end = resume(game, gap_ms=2000 if case == "long" else 500,
                             screen_delta=3 if case == "skipped_screen" else 1)
    d = Decoder(game)
    assert d.decode(start, PLAY).active
    if case == "other_screen":
        gap[0]["data"]["mode"] = "select"
    if case == "gap_capture_lost":
        gap[0]["data"]["capture_ready"] = False
    if case != "gap_unobserved":
        assert not d.decode(gap, PLAY).active
    else:
        # Inactive play not observed in init; result instead gives end fence.
        gap[0]["data"]["mode"] = "result"
        assert not d.decode(gap, RESULT).active
    if case == "old":
        end[2]["data"]["observed_at_ms"] = 999
    elif case == "equal":
        end[2]["data"]["observed_at_ms"] = 1000
    elif case == "no_score":
        end[2]["data"].update(valid=False, score_valid=False, ex_score_valid=False,
                             score_display=None, score=None, ex_score=None, observed_at_ms=None)
    elif case == "capture_lost":
        end[0]["data"]["capture_ready"] = False
    elif case == "same_sequence":
        end[2]["sequence"] = 7  # newer play but same screen sequence, altered payload
        end[0]["sequence"] = 5
        with pytest.raises(ValueError):
            d.decode(end, PLAY)
        return
    assert not d.decode(end, PLAY).active


def test_r3_capture_resume_is_not_result_resume():
    d = Decoder("sdvx")
    rows = result("sdvx", "B", 1000, 4)
    assert d.decode(rows, RESULT).live_correlated
    _, gap, end = resume()
    gap[1]["timestamp_ms"] = 1000
    gap[3] = dict(rows[3], sequence=6, timestamp_ms=1100, play_id=None,
                  data=samples("sdvx", "inactive", 1000)[3]["data"])
    assert not d.decode(gap, PLAY).active
    end[3] = gap[3]
    assert not d.decode(end, PLAY).active


@pytest.mark.parametrize("game,field,value", [
    ("iidx", "bp", 12), ("iidx", "ex_score", 2167),
    ("iidx", "judge", dict(pg=1021, gr=125, gd=12, bd=3, pr=8, cb=6)),
    ("iidx", "valid", False),
    ("sdvx", "score", 9876544), ("sdvx", "ex_score", 5433),
    ("sdvx", "score_valid", False), ("sdvx", "score_display", "ex_score"),
])
@pytest.mark.parametrize("first_tool", [PLAY, RESULT])
def test_r4_conflict_sticky_until_new_time(game, field, value, first_tool):
    d = Decoder(game)
    start = play(game, "B", 1000)
    assert d.decode(start, first_tool).active
    changed = deepcopy(start)
    changed[2]["sequence"] += 2
    changed[2]["timestamp_ms"] += 1
    p = changed[2]["data"]
    p[field] = value
    if game == "sdvx" and field in ("score_valid", "score_display"):
        p.update(score_valid=False, score=None, valid=False)
    assert not d.decode(changed, PLAY).active
    start[2]["sequence"] += 4
    start[2]["timestamp_ms"] += 2
    assert not d.decode(start, PLAY).active
    new = deepcopy(start)
    new[2]["sequence"] += 2
    new[2]["timestamp_ms"] += 1
    new[2]["data"]["observed_at_ms"] += 3
    assert d.decode(new, PLAY).active


@pytest.mark.parametrize("game", ["iidx", "sdvx"])
def test_r4_same_batch_conflict_sticks_to_next_call(game):
    d = Decoder(game)
    start = play(game, "B", 1000)
    changed = deepcopy(start[2])
    changed["sequence"] += 2
    changed["data"]["ex_score"] += 1
    assert not d.decode(start + [changed], PLAY).active
    start[2]["sequence"] += 4
    assert not d.decode(start, PLAY).active


@pytest.mark.parametrize("game", ["iidx", "sdvx"])
def test_r4_heartbeat_is_not_conflict(game):
    d = Decoder(game)
    rows = play(game, "B", 1000)
    first = d.decode(rows, PLAY)
    rows[2]["timestamp_ms"] += 100
    rows[2]["sequence"] += 2
    next = d.decode(rows, PLAY)
    assert first.scores == next.scores and first.observed_ms == next.observed_ms == 1000


@pytest.mark.parametrize("game", ["iidx", "sdvx"])
def test_r4_future_stamp_does_not_poison_lower_but_fresh_observation(game):
    d = Decoder(game)
    rows = play(game, "B", 1000)
    assert d.decode(rows, PLAY, now_ms=1000).active
    future = deepcopy(rows)
    future[2]["sequence"] += 2
    future[2]["timestamp_ms"] = 9000
    future[2]["data"]["observed_at_ms"] = 9000
    invalid = d.decode(future, PLAY, now_ms=1050)
    assert invalid.observed_ms == 9000  # FreshnessGuard must reject at actual receipt.
    next_rows = deepcopy(rows)
    next_rows[2]["sequence"] += 4
    next_rows[2]["timestamp_ms"] = 1100
    next_rows[2]["data"]["observed_at_ms"] = 1100
    view = d.decode(next_rows, PLAY, now_ms=1100)
    assert view.active and view.observed_ms == 1100


@pytest.mark.parametrize("game", ["iidx", "sdvx"])
def test_r2_active_screen_retained_within_conflicting_result_batch(game):
    d = Decoder(game)
    b = play(game, "B", 4000, 3)
    a = result(game, "A", 5000, 4)
    # Even where A's publications claim to be newer, an explicit preceding
    # play screen B inside this batch contradicts its current attribution.
    assert d.decode(b[:1] + a, RESULT).result is None
    a_new = deepcopy(a)
    a_new[2]["timestamp_ms"] = a_new[3]["timestamp_ms"] = 1000
    assert d.decode(a_new, RESULT).result is None
    f = d.decode(result(game, "B", 5000, 4), RESULT)
    assert f.live_correlated and f.result_play_ref == "B"
