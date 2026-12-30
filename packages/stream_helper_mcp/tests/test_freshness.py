from dataclasses import replace
import pytest

from stream_helper_mcp.freshness import FreshnessGuard,Observation,Sample

class Clock:
    def __init__(self,wall=1_800_000_000_000,mono=5_000_000_000):
        self.wall=wall
        self.mono=mono
    def __call__(self): return Sample(self.wall,self.mono)
    def advance(self,n): self.wall+=n; self.mono+=n*1_000_000

def obs(game,at,session="s",generation="g",play="p"):
    return Observation((game,session,generation,play),at)

@pytest.mark.parametrize("game,ttl",[("iidx",5000),("sdvx",1000)])
@pytest.mark.parametrize("age",[0,1,999,1000,1001,4999,5000,None,-1])
def test_boundaries(game,ttl,age):
    c=Clock(); g=FreshnessGuard(c)
    o=obs(game,c.wall-age if age is not None else None)
    f=g.receive(o)
    if age is None or age<0: assert f.state=="timestamp_invalid"
    elif age>=ttl: assert f.state=="expired" and f.valid_for_ms==0
    else: assert (f.state,f.age_ms,f.valid_for_ms)==("valid",age,ttl-age)

@pytest.mark.parametrize("game,age,delta",[("sdvx",999,1),("sdvx",900,200),("iidx",4999,1)])
def test_final_recheck_expiry(game,age,delta):
    c=Clock(); g=FreshnessGuard(c); o=obs(game,c.wall-age)
    assert g.receive(o).state=="valid"
    c.advance(delta)
    assert g.evaluate(o).state=="expired"
    assert g.receive(o).state=="expired"

def test_heartbeats_do_not_extend():
    c=Clock(); g=FreshnessGuard(c); o=obs("sdvx",c.wall)
    assert g.receive(o).valid_for_ms==1000
    for _ in range(9):
        c.advance(100)
        assert g.receive(o).valid_for_ms==1000-(_+1)*100
    c.advance(100); assert g.receive(o).state=="expired"
    c.advance(1); assert g.receive(obs("sdvx",c.wall)).state=="valid"

@pytest.mark.parametrize("kind",["wall_back","mono_back","wall_jump","mono_jump"])
def test_clock_jump(kind):
    c=Clock(); g=FreshnessGuard(c); o=obs("sdvx",c.wall)
    assert g.receive(o).state=="valid"
    if kind=="wall_back": c.wall-=1
    elif kind=="mono_back": c.mono-=1
    elif kind=="wall_jump": c.wall+=50
    else: c.mono+=50_000_000
    assert g.evaluate(o).state=="timestamp_invalid"
    # Restoring clocks does not revive same observed value.
    c.wall=1_800_000_000_000; c.mono=5_000_000_000
    assert g.receive(o).state!="valid"

def test_microdifference_no_ttl_relaxation():
    c=Clock(); g=FreshnessGuard(c); o=obs("sdvx",c.wall-998)
    assert g.receive(o).state=="valid"
    c.wall+=1; c.mono+=500_000
    assert g.evaluate(o).state=="valid"
    c.wall+=1; c.mono+=500_000
    assert g.evaluate(o).state=="expired"

@pytest.mark.parametrize("bad",[True,float("nan"),float("inf"),-1,"5",1.2,253402300800000])
def test_invalid_timestamps(bad):
    c=Clock(); g=FreshnessGuard(c)
    assert g.receive(obs("sdvx",bad)).state=="timestamp_invalid"

@pytest.mark.parametrize("field",["session","generation","play"])
def test_context_switch_old_value_no_revival(field):
    c=Clock(); g=FreshnessGuard(c); o=obs("sdvx",c.wall)
    assert g.receive(o).state=="valid"
    assert g.receive(obs("sdvx",c.wall,**{field:"new"})).state!="valid"
    c.advance(1)
    assert g.receive(obs("sdvx",c.wall,**{field:"new"})).state=="valid"

def test_inactive_and_capture_invalidates():
    c=Clock(); g=FreshnessGuard(c); o=obs("iidx",c.wall)
    assert g.receive(o).state=="valid"
    assert g.receive(o,eligible=False).state=="unavailable"
    assert g.receive(o).state!="valid"
    c.advance(1); assert g.receive(obs("iidx",c.wall)).state=="valid"

def test_reversed_observation_after_newer():
    c=Clock(); g=FreshnessGuard(c); old=obs("sdvx",c.wall)
    g.receive(old); c.advance(2); g.receive(obs("sdvx",c.wall))
    assert g.receive(old).state=="timestamp_invalid"

def test_initial_future_observation_does_not_revive_and_does_not_poison_watermark():
    c=Clock(); g=FreshnessGuard(c)
    future=obs("sdvx",c.wall+100)
    assert g.receive(future).state=="timestamp_invalid"
    c.advance(1)
    assert g.receive(obs("sdvx",c.wall)).state=="valid"
    c.advance(99)
    assert g.receive(future).state=="timestamp_invalid"
    c.advance(1)
    assert g.receive(obs("sdvx",c.wall)).state=="valid"

@pytest.mark.parametrize("game",["iidx","sdvx"])
def test_initial_ineligible_same_observation_sticky(game):
    c=Clock(); g=FreshnessGuard(c); o=obs(game,c.wall)
    assert g.receive(o,eligible=False).state=="unavailable"
    c.advance(1)
    assert g.receive(o).state!="valid"
    assert g.receive(obs(game,c.wall)).state=="valid"

def test_reject_capacity_safe_stop(monkeypatch):
    import stream_helper_mcp.freshness as mod
    monkeypatch.setattr(mod,"MAX_REJECTED",2)
    c=Clock(); g=FreshnessGuard(c)
    for _ in range(3):
        c.advance(1)
        assert g.receive(obs("sdvx",c.wall+100)).state=="timestamp_invalid"
    assert g.receive(obs("sdvx",c.wall)).state=="timestamp_invalid"

def test_small_wall_rollback_between_two_evaluations():
    c=Clock(); g=FreshnessGuard(c); o=obs("sdvx",c.wall)
    assert g.receive(o).state=="valid"
    c.advance(100); assert g.evaluate(o).state=="valid"
    c.wall-=1; c.mono+=1_000_000
    assert g.evaluate(o).state=="timestamp_invalid"

def test_small_mono_rollback_between_two_evaluations():
    c=Clock(); g=FreshnessGuard(c); o=obs("sdvx",c.wall)
    assert g.receive(o).state=="valid"
    c.advance(100); assert g.evaluate(o).state=="valid"
    c.wall+=1; c.mono-=1_000_000
    assert g.evaluate(o).state=="timestamp_invalid"
