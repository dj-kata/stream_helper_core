"""Synthetic snapshots shaped after both src/developer_api_state.py publishers."""
import time


def samples(game, case, now=None):
    if game not in ("iidx", "sdvx") or case not in (
        "select", "play", "pending", "confirmed", "ambiguous", "inactive"
    ):
        raise ValueError("invalid fixture")
    now = time.time_ns() // 1_000_000 if now is None else now
    iidx = game == "iidx"
    active = case == "play"
    mode = {"play": "play", "select": "select", "inactive": "init"}.get(case, "result")
    status = {"confirmed": "confirmed", "ambiguous": "confirmed", "pending": "pending"}.get(case, "inactive")
    confirmed = status == "confirmed"
    session = "demo-" + game
    pid = session + "-2" if mode in ("play", "result") else None

    def event(topic, data, ref=None, seq=4):
        return dict(version=1, type=topic, session_id=session, play_id=ref,
                    sequence=seq, timestamp_ms=now, data=data)

    music = (dict(title="Sample", style="SP", difficulty="ANOTHER", level=12, notes=2000,
                  source="select") if iidx else
             dict(title="Sample", difficulty="EXH", level=16, source="detect"))
    screen = dict(mode=mode, capture_ready=True)
    play = dict(active=active, valid=active, observed_at_ms=now if active else None,
                music=music.copy() if pid else None)
    result = dict(status=status, music=None, previous=None, lamp=None, ex_score=None,
                  chart_changed=None, confirmation_sequence=None)
    if iidx:
        layout = "sp_1p_l_new"
        screen.update(layout=layout if active else None)
        judge = dict(pg=1020, gr=125, gd=12, bd=3, pr=8, cb=6)
        play.update(layout=layout if pid else None, judge=judge if active else None,
                    ex_score=2165 if active else None, bp=11 if active else None)
        result.update(bp=None, option=None, dead=None, judge=None)
        if confirmed:
            result.update(ex_score=2165, bp=11, judge=judge, dead=False,
                          option=dict(arrange="RANDOM", battle=False, gauge=None, assist=None,
                                      flip=None, allscratch=False, regularspeed=False),
                          previous=dict(ex_score=2100, bp=20, lamp="clear"))
    else:
        screen.update(score_display="score" if mode == "result" else None)
        play.update(score_display="score" if active else None, score_valid=active,
                    ex_score_valid=active, score=9876543 if active else None,
                    ex_score=5432 if active else None)
        result.update(score=None, grade=None, updated=None, score_display=None)
        if confirmed:
            result.update(score=9876543, ex_score=5432, grade="AAA+", updated=True,
                          score_display="score", previous=dict(score=9800000, ex_score=None, lamp="played"))
    if confirmed:
        result.update(music=dict(music, source="result"), lamp="clear",
                      confirmation_sequence=4, chart_changed=False)
    return [event("screen", screen, pid if active else None),
            event("select", dict(music=dict(music, source="select") if mode == "select" else None)),
            event("play", play, pid),
            event("result", result, session + "-1" if case == "ambiguous" else
                  pid if mode == "result" else None)]
