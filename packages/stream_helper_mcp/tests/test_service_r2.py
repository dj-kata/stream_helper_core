"""R2 response-generation and isolated stdio nanosecond boundary regressions."""
import asyncio
from dataclasses import replace
import json
import sys

import pytest
from jsonschema import Draft202012Validator
from mcp import Client, StdioServerParameters

from stream_helper_mcp.adapter import SyntheticAdapter
from stream_helper_mcp.freshness import Sample
from stream_helper_mcp.service import Service


@pytest.mark.parametrize("game,ttl",[("iidx",5000),("sdvx",1000)])
@pytest.mark.parametrize("wall_delta,mono_delta,state,display_ms",[
    (0,999_998,"valid",0),    # monotonic has 1 ns remaining
    (0,999_999,"expired",0),  # monotonic at exact deadline
    (1,500_000,"expired",0),  # wall expires first
])
def test_r2_final_response_rechecks_both_clocks(game,ttl,wall_delta,mono_delta,state,display_ms):
    start=Sample(1_800_000_000_000,10_000_000_000,1)
    fixture=SyntheticAdapter("both-play",lambda:start).observe(game)
    frame=replace(fixture,observed_ms=start.wall_ms-(ttl-1))
    class Adapter:
        def observe(self,game): return frame
    samples=iter([start,start,Sample(start.wall_ms+wall_delta,start.mono_ns+mono_delta,1)])
    r=Service(Adapter(),lambda:next(samples)).current_play(game)
    d=r.data
    assert (d.freshness,d.age_ms,d.valid_for_ms)==(state,ttl-1+wall_delta,display_ms)
    assert d.score_observed_at is not None and r.ok
    assert d.scores.valid==(state=="valid")
    assert (d.scores.ex_score is not None)==(state=="valid")
    assert ("LIVE_SCORE_EXPIRED" in r.warnings)==(state=="expired")


@pytest.mark.parametrize("era",["legacy","2026-07-28"])
def test_r2_subms_stdio_schema_and_values(era):
    # The real serve() / Service / SDK stdio pipeline is exercised. Only the
    # clock and synthetic adapter are supplied deterministically in the child:
    # no changes to the production CLI and no dependency on process scheduling.
    script=r"""
from dataclasses import replace
import anyio
from stream_helper_mcp import server
from stream_helper_mcp.adapter import SyntheticAdapter
from stream_helper_mcp.freshness import Sample
from stream_helper_mcp.service import Service
sample=Sample(1_800_000_000_000,10_000_000_000,1)
class Adapter:
    def observe(self,game):
        frame=SyntheticAdapter("both-play",lambda:sample).observe(game)
        age=4999 if game=="iidx" else 999
        return replace(frame,observed_ms=sample.wall_ms-age)
server.Service=lambda adapter: Service(Adapter(),lambda:sample)
anyio.run(server.serve,"both-play")
"""
    async def run():
        params=StdioServerParameters(command=sys.executable,args=["-c",script],env={"PYTHONUTF8":"1"})
        async with Client(params,mode=era,read_timeout_seconds=10) as client:
            schema=next(t.output_schema for t in (await client.list_tools()).tools if t.name=="get_current_play")
            for game,age in (("iidx",4999),("sdvx",999)):
                r=await client.call_tool("get_current_play",{"game":game})
                assert not r.is_error
                assert json.loads(r.content[0].text)==r.structured_content
                Draft202012Validator(schema).validate(r.structured_content)
                d=r.structured_content["data"]
                assert (d["freshness"],d["age_ms"],d["valid_for_ms"])==("valid",age,0)
                assert d["scores"]["valid"] is True and d["scores"]["ex_score"] is not None
    asyncio.run(run())
