import pytest
from dataclasses import replace
from stream_helper_mcp.adapter import SyntheticAdapter, FIXTURES, Frame
from stream_helper_mcp.service import Service, TOOL_NAMES
from stream_helper_mcp.freshness import Sample
from stream_helper_mcp.domain import SDVXScore

class Clock:
    def __init__(self): self.wall=1_800_000_000_000; self.mono=1_000_000_000
    def __call__(self): return Sample(self.wall,self.mono)

def service(fixture):
    c=Clock()
    return Service(SyntheticAdapter(fixture,c),c)

@pytest.mark.parametrize("fixture",[x for x in FIXTURES if not x.endswith("adapter-error")])
def test_each_fixture_all_tools(fixture):
    s=service(fixture)
    for game in ("iidx","sdvx"):
        for tool in TOOL_NAMES:
            r=s.call(tool,game)
            assert r.ok and r.source_mode=="synthetic" and r.game==game
            assert "SYNTHETIC_ONLY" in r.warnings
            if tool=="get_current_result": assert r.data.target_result_ref is None

@pytest.mark.parametrize("fixture,expected",[("both-play","observed"),("iidx-only","partial"),("sdvx-only","partial"),("both-unavailable","unavailable")])
def test_all_status_and_capabilities(fixture,expected):
    s=service(fixture)
    for name in ("get_status","get_capabilities"):
        r=s.call(name,"all")
        assert r.status==expected
        assert [x.game for x in r.data.games]==["iidx","sdvx"]
        assert all(x.data.real_connection=="not_attempted" for x in r.data.games)

@pytest.mark.parametrize("fixture,style",[("iidx-sp-play","SP"),("iidx-dp-play","DP")])
def test_iidx_style(fixture,style):
    d=service(fixture).current_play("iidx").data
    assert d.music.style==style and d.selected_chart is None and d.scores.ex_score==2165 and d.scores.bp==11
    assert d.scores.judge.pgreat==1020 and d.scores.judge.great==125
    assert d.option==("RANDOM" if style=="DP" else None)

def test_zero():
    v=service("iidx-zero").current_play("iidx").data.scores
    assert v.valid and v.ex_score==v.bp==0

@pytest.mark.parametrize("fixture,normal,ex,valid,display",[
    ("sdvx-normal-play",8765432,4321,True,"score"),
    ("sdvx-ex-play",None,0,False,"ex_score"),
    ("sdvx-normal-invalid",None,4321,False,"score"),
    ("sdvx-ex-invalid",8765432,None,False,"score"),
    ("sdvx-invalid",None,None,False,"score"),
    ("sdvx-calibration-insufficient",None,None,False,"score"),
])
def test_sdvx_flags(fixture,normal,ex,valid,display):
    v=service(fixture).current_play("sdvx").data.scores
    assert (v.score,v.ex_score,v.valid,v.score_display)==(normal,ex,valid,display)
    assert v.score_valid==(normal is not None) and v.ex_score_valid==(ex is not None)

@pytest.mark.parametrize("fixture,has_score",[
    ("sdvx-normal-play",True),
    ("sdvx-ex-play",True),
    ("sdvx-normal-invalid",True),
    ("sdvx-ex-invalid",True),
    ("sdvx-invalid",False),
    ("sdvx-calibration-insufficient",False),
])
def test_sdvx_observation_presence(fixture,has_score):
    c=Clock(); a=SyntheticAdapter(fixture,c)
    frame=a.observe("sdvx")
    assert frame.observed_ms==(c.wall if has_score else None)
    # Check the raw synthetic adapter contract independently of normalization.
    assert frame.scores.valid==(frame.scores.score_valid and frame.scores.ex_score_valid)
    r=Service(a,c).current_play("sdvx")
    d=r.data
    assert r.status=="observed" and d.active and d.capture_ready
    assert d.freshness==("valid" if has_score else "unavailable")
    if has_score:
        assert d.score_observed_at==r.observed_at and d.age_ms==0 and d.valid_for_ms==1000
    else:
        assert d.score_observed_at is d.age_ms is d.valid_for_ms is None
        assert d.scores.score is d.scores.ex_score is None
        assert not d.scores.score_valid and not d.scores.ex_score_valid and not d.scores.valid
        assert "SCORE_NOT_VALID" in r.warnings
        assert "CLOCK_INVALID" not in r.warnings and "LIVE_SCORE_EXPIRED" not in r.warnings

def test_sdvx_expired_observation_is_not_unavailable():
    r=service("sdvx-expired").current_play("sdvx")
    d=r.data
    assert d.freshness=="expired" and d.score_observed_at is not None
    assert d.age_ms==1000 and d.valid_for_ms==0
    assert d.scores.score is d.scores.ex_score is None
    assert not d.scores.score_valid and not d.scores.ex_score_valid and not d.scores.valid
    assert "LIVE_SCORE_EXPIRED" in r.warnings

@pytest.mark.parametrize("score,ex,display",[(0,0,"score"),(0,None,"score"),(None,0,"ex_score")])
def test_sdvx_zero_is_observed(score,ex,display):
    # Zero is a legitimate recognized value, not a missing score.
    c=Clock(); base=SyntheticAdapter("sdvx-normal-play",c).observe("sdvx")
    scores=SDVXScore(score=score,score_valid=score is not None,
                     ex_score=ex,ex_score_valid=ex is not None,
                     valid=score is not None and ex is not None,score_display=display)
    class Adapter:
        def observe(self,game): return replace(base,scores=scores)
    d=Service(Adapter(),c).current_play("sdvx").data
    assert d.freshness=="valid" and d.score_observed_at is not None
    assert (d.scores.score,d.scores.ex_score)==(score,ex)
    assert d.scores.valid==((score is not None) and (ex is not None))

def test_sdvx_service_normalizes_after_display_and_flags():
    # Defensive boundary: raw frame may carry an obsolete aggregate flag or
    # the previous normal value at a display mode transition. Do not expose
    # them as current values. This is synthetic injection, not a claim about
    # the real SDVX API producing these combinations.
    c=Clock(); base=SyntheticAdapter("sdvx-normal-play",c).observe("sdvx")
    class Adapter:
        current=base
        def observe(self,game): return self.current
    a=Adapter(); s=Service(a,c)
    assert s.current_play("sdvx").data.scores.valid
    c.wall+=1; c.mono+=1_000_000
    a.current=replace(base,observed_ms=c.wall,scores=base.scores.model_copy(update={"score_display":"ex_score"}))
    d=s.current_play("sdvx").data
    assert d.scores.score is None and not d.scores.score_valid and d.scores.ex_score==4321
    assert not d.scores.valid
    c.wall+=1; c.mono+=1_000_000
    a.current=replace(base,observed_ms=c.wall,scores=base.scores.model_copy(update={"ex_score_valid":False}))
    d=s.current_play("sdvx").data
    assert d.scores.score==8765432 and d.scores.ex_score is None and not d.scores.valid
    assert d.freshness=="valid"

@pytest.mark.parametrize("route",["current_play","status","capabilities"])
def test_sdvx_missing_observation_fences_old_value_and_recovers(route):
    c=Clock(); good=SyntheticAdapter("sdvx-normal-play",c).observe("sdvx")
    class Adapter:
        current=good
        def observe(self,game): return self.current
    a=Adapter(); s=Service(a,c)
    assert s.current_play("sdvx").data.scores.valid
    c.wall+=1; c.mono+=1_000_000
    unknown=SyntheticAdapter("sdvx-invalid",c).observe("sdvx")
    a.current=unknown
    if route=="current_play":
        r=s.current_play("sdvx")
        assert r.data.freshness=="unavailable"
        assert r.data.score_observed_at is r.data.age_ms is r.data.valid_for_ms is None
        assert "CLOCK_INVALID" not in r.warnings
    else:
        getattr(s,route)("sdvx")
    a.current=good
    stale=s.current_play("sdvx").data
    assert stale.scores is None or (stale.scores.score is None and stale.scores.ex_score is None)
    c.wall+=1; c.mono+=1_000_000
    a.current=SyntheticAdapter("sdvx-normal-play",c).observe("sdvx")
    r=s.current_play("sdvx")
    assert r.data.scores.valid and r.data.freshness=="valid"
    assert r.data.score_observed_at==r.observed_at

def test_sdvx_missing_score_not_clock_error_but_future_observation_is():
    c=Clock(); base=SyntheticAdapter("sdvx-normal-play",c).observe("sdvx")
    class Adapter:
        current=replace(base,observed_ms=c.wall+10)
        def observe(self,game): return self.current
    a=Adapter(); s=Service(a,c)
    r=s.current_play("sdvx")
    assert r.data.freshness=="timestamp_invalid" and "CLOCK_INVALID" in r.warnings
    a.current=SyntheticAdapter("sdvx-invalid",c).observe("sdvx")
    r=s.current_play("sdvx")
    assert r.data.freshness=="unavailable" and "CLOCK_INVALID" not in r.warnings

@pytest.mark.parametrize("game",["iidx","sdvx"])
def test_expired_scores(game):
    d=service(f"{game}-expired").current_play(game).data
    assert d.freshness=="expired" and d.valid_for_ms==0
    assert d.scores.ex_score is None and not d.scores.valid

@pytest.mark.parametrize("game",["iidx","sdvx"])
@pytest.mark.parametrize("variant,status",[("result","confirmed"),("pending","pending"),("delayed","unavailable"),
                     ("session-change","unavailable"),("generation-change","unavailable"),("retry","inactive"),("ended","inactive"),("capture-lost","unavailable")])
def test_results(game,variant,status):
    d=service(f"{game}-{variant}").current_result(game).data
    assert d.result_status==status and d.target_result_ref is None
    if status!="confirmed":
        assert d.metrics is d.previous is d.music is d.play_ref is None
    else:
        assert d.metrics is not None and d.previous is not None
        assert d.previous_definition=="saved_before_current_registration"

def test_result_null_previous():
    d=service("iidx-result-null").current_result("iidx").data
    assert d.metrics.ex_score is None and d.metrics.bp is None
    d=service("iidx-result-no-update").current_result("iidx").data
    assert d.metrics.ex_score<d.previous.ex_score

@pytest.mark.parametrize("game,variant",[("iidx","select"),("iidx","option"),("sdvx","select"),("sdvx","decide")])
def test_select_no_scores(game,variant):
    d=service(f"{game}-{variant}").current_play(game).data
    assert d.scores is None and d.play_ref is None and not d.active and d.selected_chart and d.music is None

def test_sdvx_unknown_chart():
    d=service("sdvx-unknown-chart").current_play("sdvx").data
    assert d.music.title is None and d.music.difficulty is None and d.selected_chart is None

def test_nonnull_result_correlation_required():
    c=Clock()
    base=SyntheticAdapter("sdvx-result",c).observe("sdvx")
    class Adapter:
        def observe(self,game): return replace(base,evidence_play_ref=None)
    d=Service(Adapter(),c).current_result("sdvx").data
    assert d.result_status=="unavailable" and d.metrics is None

def test_sdvx_normal_result_includes_score():
    d=service("sdvx-result").current_result("sdvx").data
    assert d.metrics.score==9890000

def test_wrong_game_rejected():
    c=Clock()
    class Adapter:
        def observe(self,game): return Frame("sdvx")
    with pytest.raises(ValueError,match="ADAPTER_GAME_MISMATCH"):
        Service(Adapter(),c).status("iidx")

@pytest.mark.parametrize("event",["status","capabilities","error"])
def test_context_observed_by_other_tool_fences_old_play(event):
    c=Clock()
    frame=SyntheticAdapter("sdvx-ex-play",c).observe("sdvx")
    class Adapter:
        current=frame
        def observe(self,game):
            if self.current is None:
                raise ValueError("unavailable")
            return self.current
    adapter=Adapter(); s=Service(adapter,c)
    assert s.current_play("sdvx").data.scores.ex_score==0
    adapter.current=replace(frame,session="next-session") if event!="error" else None
    if event=="error":
        with pytest.raises(ValueError): s.status("sdvx")
    else:
        getattr(s,event)("sdvx")
    adapter.current=frame
    # A formerly fresh score must not resurrect on the old context.
    result=s.current_play("sdvx").data
    assert result.scores is None or result.scores.ex_score is None

def test_response_generation_uses_one_final_sample():
    from stream_helper_mcp.freshness import Sample
    # Keep observed timestamp fixed; call steps advance 1 ms each, crossing
    # the boundary only at generation, after the earlier validity probe.
    c=Clock()
    at=c.wall-997
    frame=replace(SyntheticAdapter("sdvx-ex-play",c).observe("sdvx"),observed_ms=at)
    class Adapter:
        def observe(self,game): return frame
    samples=iter([Sample(c.wall,c.mono),Sample(c.wall+1,c.mono+1_000_000),
                  Sample(c.wall+3,c.mono+3_000_000)])
    s=Service(Adapter(),lambda:next(samples))
    r=s.current_play("sdvx")
    assert r.data.age_ms==1000 and r.data.freshness=="expired"
    assert r.data.scores.ex_score is None

@pytest.mark.parametrize("name",["status","capabilities"])
def test_all_partial_adapter_exception(name):
    c=Clock()
    class Adapter:
        def observe(self,game):
            if game=="sdvx": raise ValueError("synthetic")
            return Frame(game)
    r=getattr(Service(Adapter(),c),name)("all")
    assert r.status=="partial"
    assert r.data.games[0].status=="observed"
    assert r.data.games[1].data.reason=="ADAPTER_FAILURE"

@pytest.mark.parametrize("name",["status","capabilities"])
def test_both_adapter_failures_propagate(name):
    c=Clock(); s=Service(SyntheticAdapter("adapter-error",c),c)
    with pytest.raises(ValueError,match="ADAPTER_FAILURE"):
        getattr(s,name)("all")


def test_iidx_hyper_distinct_difficulty():
    r=service("iidx-hyper-play").current_play("iidx").data
    assert r.music.difficulty=="HYPER" and r.music.level==10 and r.music.chart_id=="fixture-iidx-hyper"

@pytest.mark.parametrize("chart_id",[None,"another-chart"])
def test_result_chart_correlation_requires_positive_identity(chart_id):
    c=Clock(); frame=SyntheticAdapter("sdvx-result",c).observe("sdvx")
    class Adapter:
        def observe(self,game): return replace(frame,result_chart_id=chart_id)
    d=Service(Adapter(),c).current_result("sdvx").data
    assert d.result_status=="unavailable" and d.chart_changed is None and d.metrics is None

def test_initial_status_ineligible_observation_cannot_reappear_as_play():
    c=Clock(); base=SyntheticAdapter("sdvx-ex-play",c).observe("sdvx")
    class Adapter:
        current=replace(base,mode="select",active=False,play_ref=None)
        def observe(self,game): return self.current
    adapter=Adapter(); s=Service(adapter,c)
    s.status("sdvx")
    adapter.current=base
    d=s.current_play("sdvx").data
    assert d.scores is None
