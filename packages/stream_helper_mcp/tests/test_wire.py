"""Decoder oracle: the expected play is set by the scenario, not the last result."""
from copy import deepcopy

import pytest

from live_samples import samples
from stream_helper_mcp.wire import Decoder

GAMES = ("iidx", "sdvx")
PLAY = "get_current_play"
RESULT = "get_current_result"


def history(game, name):
    rows = samples(game, "confirmed", 100)
    screen, select, play, result = rows
    if name == "reordered":
        return [result, play, select, screen]
    if name == "corrected_chart":
        result["data"]["music"]["title"] = "Corrected"
        result["data"]["chart_changed"] = True
    elif name == "contradiction":
        result["data"]["music"]["title"] = "Other"
    elif name == "retry":
        play["play_id"] = "next-copy-of-same-chart"
    elif name == "late":
        result["play_id"] = "prior"
        result["timestamp_ms"] += 1
    elif name == "missing_result_id":
        result["play_id"] = None
    elif name == "missing_play_id":
        play["play_id"] = None
    elif name == "capture":
        screen["data"]["capture_ready"] = False
    elif name == "active":
        play["data"]["active"] = True
    elif name == "return":
        rows.extend([dict(samples(game, "inactive", 101)[0], sequence=5),
                     dict(screen, sequence=6, timestamp_ms=102)])
    elif name == "older_play_snapshot":
        play["timestamp_ms"] += 10
    elif name == "mixed_event":
        rows.insert(3, dict(result, play_id="previous", sequence=3,
                           data=dict(result["data"], confirmation_sequence=3)))
    elif name == "transition":
        before = samples(game, "play", 90)
        for e in before:
            e["sequence"] = 3
        return before + rows
    elif name == "pending":
        return samples(game, "pending", 100)
    elif name == "pending_after_old_result":
        rows.append(dict(samples(game, "pending", 101)[3], sequence=5))
    elif name == "missing_music":
        result["data"]["music"] = None
    elif name == "previous_confirm_republished":
        result["sequence"] += 10
    elif name == "confirmed":
        pass
    else:
        raise AssertionError(name)
    return rows


@pytest.mark.parametrize("game", GAMES)
@pytest.mark.parametrize("case,expected", [
    *[(n, "confirmed") for n in ("confirmed", "reordered", "corrected_chart", "transition",
                                 "previous_confirm_republished")],
    *[(n, "pending") for n in ("pending", "pending_after_old_result")],
    *[(n, "unavailable") for n in ("contradiction", "retry", "late", "missing_result_id",
                                    "missing_play_id", "capture", "active", "return",
                                    "older_play_snapshot", "mixed_event", "missing_music")],
])
def test_result_oracle(game, case, expected):
    frame = Decoder(game).decode(history(game, case), RESULT)
    assert frame.result_state == expected
    if expected == "confirmed":
        assert frame.result_play_ref == "demo-" + game + "-2" == frame.evidence_play_ref
        assert frame.live_correlated and frame.confirmation_sequence == 4
        assert frame.chart.chart_id is None and frame.result_chart_id is None
        assert frame.chart_changed is (case == "corrected_chart")
        assert frame.result.ex_score == (2165 if game == "iidx" else 5432)
        assert frame.previous is not None
    else:
        assert frame.result is frame.previous is frame.confirmation_sequence is None
        assert frame.result_play_ref is frame.chart is None


@pytest.mark.parametrize("game", GAMES)
def test_confirmation_not_outer_sequence(game):
    decoder = Decoder(game)
    rows = history(game, "confirmed")
    assert decoder.decode(rows, RESULT).confirmation_sequence == 4
    rows[3]["sequence"] += 30
    assert decoder.decode(rows, RESULT).confirmation_sequence == 4
    rows[3]["sequence"] += 1
    rows[3]["data"]["ex_score"] += 1
    assert decoder.decode(rows, RESULT).result is None


@pytest.mark.parametrize("game", GAMES)
@pytest.mark.parametrize("key,value", [
    ("version", True), ("version", 2), ("type", "unknown"), ("timestamp_ms", False),
    ("timestamp_ms", -1), ("sequence", 0), ("sequence", True), ("sequence", 1.0),
    ("session_id", ""), ("session_id", "other"), ("play_id", 3), ("data", None),
    ("unrecognized", "PRIVATE_WIRE"),
])
def test_invalid_envelope(game, key, value):
    rows = samples(game, "play")
    rows[2][key] = value
    with pytest.raises(ValueError, match="^INVALID_WIRE$") as exc:
        Decoder(game).decode(rows, PLAY)
    assert exc.value.__context__ is None


@pytest.mark.parametrize("game", GAMES)
@pytest.mark.parametrize("n,key,value", [
    (0, "capture_ready", 1), (0, "mode", "loading"), (2, "valid", 1),
    (2, "active", 1), (2, "ex_score", False), (2, "observed_at_ms", False),
    (3, "confirmation_sequence", 5), (3, "chart_changed", 0), (3, "status", "other"),
])
def test_invalid_payload(game, n, key, value):
    rows = history(game, "confirmed")
    rows[n]["data"][key] = value
    with pytest.raises(ValueError, match="INVALID_WIRE"):
        Decoder(game).decode(rows, RESULT)


@pytest.mark.parametrize("game", GAMES)
def test_sequence_and_session_fences(game):
    decoder = Decoder(game)
    rows = samples(game, "play")
    assert decoder.decode(rows, PLAY).active
    assert decoder.decode(rows + rows, PLAY).active
    rows[2]["sequence"] += 13
    assert decoder.decode(rows, PLAY).active
    with pytest.raises(ValueError):
        decoder.decode(rows[:-1], PLAY)
    with pytest.raises(ValueError):
        decoder.decode([*rows, dict(rows[2], sequence=16)], PLAY)
    with pytest.raises(ValueError):
        decoder.decode([*rows, dict(rows[2], play_id="different")], PLAY)
    new = [dict(e, session_id="next", sequence=1) for e in rows]
    assert decoder.decode(new, PLAY).active
    with pytest.raises(ValueError):
        decoder.decode(rows, PLAY)


@pytest.mark.parametrize("game", GAMES)
def test_screen_only_and_wrong_game(game):
    rows = samples(game, "play")
    for tool in ("get_status", "get_capabilities"):
        frame = Decoder(game).decode(rows[:1], tool)
        assert frame.screen_only and frame.scores is None
        with pytest.raises(ValueError):
            Decoder("sdvx" if game == "iidx" else "iidx").decode(rows[:1], tool)
        with pytest.raises(ValueError):
            Decoder(game).decode(rows, tool)


@pytest.mark.parametrize("game", GAMES)
def test_missing_play_id_and_invalidated_frame(game):
    rows = samples(game, "play")
    rows[0]["play_id"] = None
    assert not Decoder(game).decode(rows, PLAY).active
    rows = samples(game, "play")
    lost = deepcopy(rows[0])
    lost["data"]["capture_ready"] = False
    lost["sequence"] = 3
    assert not Decoder(game).decode([lost] + rows, PLAY).active


@pytest.mark.parametrize("style,battle", [("SP", False), ("DP", False), ("DP", True)])
def test_iidx_fields(style, battle):
    rows = samples("iidx", "play")
    rows[2]["data"]["music"]["style"] = style
    rows[0]["data"]["layout"] = rows[2]["data"]["layout"] = style.lower() + "_1p_l_new"
    play = Decoder("iidx").decode(rows, PLAY)
    assert play.chart.style == style and play.option is None
    assert tuple(play.scores.judge.model_dump().values()) == (1020, 125, 12, 3, 8, 6)
    rows[2]["data"]["valid"] = False
    invalid = Decoder("iidx").decode(rows, PLAY)
    assert not invalid.scores.valid and invalid.scores.judge is invalid.scores.ex_score is None
    rows = samples("iidx", "confirmed")
    for pos in (2, 3):
        rows[pos]["data"]["music"]["style"] = style
    rows[3]["data"]["option"]["battle"] = battle
    rows[3]["data"].update(dead=True, ex_score=0, bp=None)
    result = Decoder("iidx").decode(rows, RESULT).result
    assert result.option.battle is battle and result.option.arrange == "RANDOM"
    assert result.judge.cb == 6 and result.dead and result.ex_score == 0 and result.bp is None


@pytest.mark.parametrize("display,normal,ex", [
    ("score", 0, 1), ("score", None, 0), ("ex_score", None, 0),
    ("score", 5, None), ("score", None, None), (None, None, None),
])
def test_sdvx_aggregate(display, normal, ex):
    rows = samples("sdvx", "play")
    p = rows[2]["data"]
    p.update(score_display=display, score=normal, ex_score=ex, score_valid=normal is not None,
             ex_score_valid=ex is not None, valid=normal is not None and ex is not None)
    if normal is ex is None:
        p["observed_at_ms"] = None
    view = Decoder("sdvx").decode(rows, PLAY).scores
    assert (view.score, view.ex_score, view.valid) == (normal, ex, p["valid"])
    p["valid"] = not p["valid"]
    with pytest.raises(ValueError):
        Decoder("sdvx").decode(rows, PLAY)


@pytest.mark.parametrize("game,mode", [("sdvx", "detect"), ("iidx", "option")])
def test_selection(game, mode):
    rows = samples(game, "select")
    rows[0]["data"]["mode"] = mode
    if game == "sdvx":
        rows[1]["data"]["music"]["source"] = "detect"
    frame = Decoder(game).decode(rows, PLAY)
    assert frame.mode == ("decide" if game == "sdvx" else "option")
    assert (frame.chart is None) is (game == "iidx")
    assert not frame.active and frame.scores is None


@pytest.mark.parametrize("game", GAMES)
def test_exit_then_result_replayed_across_connections(game):
    decoder = Decoder(game)
    rows = history(game, "confirmed")
    assert decoder.decode(rows, RESULT).live_correlated
    status = dict(samples(game, "inactive", 110)[0], sequence=5)
    assert decoder.decode([status], "get_status").mode == "init"
    rows[0].update(sequence=6, timestamp_ms=120)
    rows[3].update(sequence=7, timestamp_ms=120)
    assert not decoder.decode(rows, RESULT).live_correlated
    rows[3]["data"]["confirmation_sequence"] = 8
    rows[3]["sequence"] = 8
    assert decoder.decode(rows, RESULT).result is None


@pytest.mark.parametrize("game", GAMES)
def test_new_attempt_then_old_play_replayed(game):
    decoder = Decoder(game)
    rows = samples(game, "play", 100)
    assert decoder.decode(rows, PLAY).active
    for seq, ref, allowed in [(6, "retry", True), (8, rows[2]["play_id"], False)]:
        rows[2]["data"]["observed_at_ms"] += 1
        for i in (0, 2):
            rows[i].update(sequence=seq, play_id=ref, timestamp_ms=100 + seq)
        assert decoder.decode(rows, PLAY).active is allowed
    replayed = history(game, "confirmed")
    for e in replayed:
        e.update(sequence=10, timestamp_ms=120)
    assert decoder.decode(replayed, RESULT).result is None


@pytest.mark.parametrize("game", GAMES)
def test_outer_sequence_cannot_replace_confirmation_for_same_play(game):
    decoder = Decoder(game)
    rows = history(game, "confirmed")
    assert decoder.decode(rows, RESULT).live_correlated
    rows[3]["sequence"] += 1
    rows[3]["data"]["confirmation_sequence"] += 1
    assert not decoder.decode(rows, RESULT).live_correlated
