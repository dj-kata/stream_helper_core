"""Real SDK client subprocess tests across both protocol eras."""
import asyncio
import json
import subprocess
import sys
from pathlib import Path
import pytest
from jsonschema import Draft202012Validator
from mcp import Client, StdioServerParameters

NAMES={"get_status","get_capabilities","get_current_play","get_current_result"}

def params(fixture="both-play",cwd=None,extra=None):
    args=["-m","stream_helper_mcp","--fixture",fixture] if extra is None else extra
    return StdioServerParameters(command=sys.executable,args=args,cwd=cwd,env={"PYTHONUTF8":"1"})

async def verify(client,name,args,schema):
    r=await client.call_tool(name,args)
    assert not r.is_error
    assert len(r.content)==1 and r.content[0].type=="text"
    assert json.loads(r.content[0].text)==r.structured_content
    Draft202012Validator(schema).validate(r.structured_content)
    assert r.structured_content["source_mode"]=="synthetic"
    return r.structured_content

@pytest.mark.parametrize("era,revision",[("legacy","2025-11-25"),("2026-07-28","2026-07-28")])
def test_protocol_all_tools(era,revision,tmp_path):
    async def run():
        work=tmp_path/"outside tree with spaces"; work.mkdir()
        async with Client(params(cwd=str(work)), mode=era,read_timeout_seconds=10) as c:
            assert c.protocol_version==revision
            tools=(await c.list_tools()).tools; assert {t.name for t in tools}==NAMES and len(tools)==4
            for t in tools:
                assert t.input_schema["additionalProperties"] is False
                assert t.input_schema["required"]==["game"]
                assert t.annotations.read_only_hint is True and t.annotations.destructive_hint is False
                assert t.annotations.idempotent_hint is True and t.annotations.open_world_hint is False
            by={t.name:t.output_schema for t in tools}
            for name in NAMES:
                for game in ("iidx","sdvx"):
                    r=await verify(c,name,{"game":game},by[name])
                    assert r["game"]==game
            for name in ("get_status","get_capabilities"):
                assert (await verify(c,name,{"game":"all"},by[name]))["status"]=="observed"
            for args in ({},{"game":"bad"},{"game":True},{"game":1},{"game":"all"},
                         {"game":"iidx","url":"http://example.invalid"},{"game":"x"*4096}):
                r=await c.call_tool("get_current_play",args)
                assert r.is_error and r.content[0].text=="INVALID_INPUT"
            r=await c.call_tool("obs_save_replay",{"game":"iidx"})
            assert r.is_error and r.content[0].text=="UNKNOWN_TOOL"
            # Read-only calls can run concurrently without mixing games.
            rows=await asyncio.gather(*[
                verify(c,"get_current_play",{"game":g},by["get_current_play"])
                for g in ["iidx","sdvx"]*4])
            assert [r["game"] for r in rows]==["iidx","sdvx"]*4
            assert all(r["data"]["scores"] is None or ("bp" in r["data"]["scores"])==(r["game"]=="iidx") for r in rows)
            task=asyncio.create_task(c.call_tool("get_current_play",{"game":"iidx"}))
            await asyncio.sleep(0)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert (await verify(c,"get_status",{"game":"iidx"},by["get_status"]))["ok"]
        # New process, no previous observations or fixture state leaked.
        async with Client(params("sdvx-ex-play"),mode=era,read_timeout_seconds=10) as c:
            r=(await c.call_tool("get_current_play",{"game":"sdvx"})).structured_content
            assert r["data"]["scores"]=={
                "score":None,"score_valid":False,"ex_score":0,"ex_score_valid":True,"valid":False,"score_display":"ex_score"}
    asyncio.run(run())

@pytest.mark.parametrize("era",["legacy","2026-07-28"])
@pytest.mark.parametrize("fixture,normal,ex,freshness",[
    ("sdvx-normal-play",8765432,4321,"valid"),
    ("sdvx-ex-play",None,0,"valid"),
    ("sdvx-normal-invalid",None,4321,"valid"),
    ("sdvx-ex-invalid",8765432,None,"valid"),
    ("sdvx-invalid",None,None,"unavailable"),
    ("sdvx-calibration-insufficient",None,None,"unavailable"),
    ("sdvx-expired",None,None,"expired"),
])
def test_sdvx_valid_and_observation_protocol(era,fixture,normal,ex,freshness):
    async def run():
        async with Client(params(fixture),mode=era,read_timeout_seconds=10) as c:
            tool=next(t for t in (await c.list_tools()).tools if t.name=="get_current_play")
            r=await verify(c,"get_current_play",{"game":"sdvx"},tool.output_schema)
            d=r["data"]; scores=d["scores"]
            assert d["capture_ready"] and d["active"] and r["status"]=="observed"
            assert (scores["score"],scores["ex_score"])==(normal,ex)
            assert scores["score_valid"]==(normal is not None)
            assert scores["ex_score_valid"]==(ex is not None)
            assert scores["valid"]==((normal is not None) and (ex is not None))
            assert d["freshness"]==freshness
            if freshness=="unavailable":
                assert d["score_observed_at"] is d["age_ms"] is d["valid_for_ms"] is None
                assert "SCORE_NOT_VALID" in r["warnings"] and "CLOCK_INVALID" not in r["warnings"]
            elif freshness=="expired":
                assert d["score_observed_at"] is not None and d["age_ms"]>=1000 and d["valid_for_ms"]==0
            else:
                assert d["score_observed_at"] is not None and d["age_ms"]<1000
    asyncio.run(run())

@pytest.mark.parametrize("era",["legacy","2026-07-28"])
def test_adapter_failure_fixed(era):
    async def run():
        async with Client(params("adapter-error"),mode=era,read_timeout_seconds=10) as c:
            for name in NAMES:
                r=await c.call_tool(name,{"game":"iidx"})
                assert r.is_error and r.content[0].text=="ADAPTER_FAILURE"
            for name in ("get_status","get_capabilities"):
                r=await c.call_tool(name,{"game":"all"})
                assert r.is_error and r.content[0].text=="ADAPTER_FAILURE"
        async with Client(params("sdvx-adapter-error"),mode=era,read_timeout_seconds=10) as c:
            for name in ("get_status","get_capabilities"):
                r=await c.call_tool(name,{"game":"all"})
                assert not r.is_error and r.structured_content["status"]=="partial"
                assert r.structured_content["data"]["games"][1]["data"]["reason"]=="ADAPTER_FAILURE"
    asyncio.run(run())

def raw(frame):
    return subprocess.run([sys.executable,"-m","stream_helper_mcp","--fixture","initial"],
                          input=frame,capture_output=True,timeout=12)

@pytest.mark.parametrize("frame",[b"\xff\n",b'{"x":1,"x":2}\n',b'{"x":"\\ud800"}\n',b'{"x":NaN}\n',
                                  b'{"x":1e999}\n',b"x"*(64*1024+1)+b"\n",b'{"x":' + b'['*40+b'0'+b']'*40+b'}\n'], ids=["utf8","duplicate","surrogate","nan","infinite","oversize","depth"])
def test_malformed_transport_fail_closed(frame):
    r=raw(frame)
    assert r.returncode==0 and r.stdout==b""
    assert r.stderr.strip()==b"MCP_INPUT_REJECTED"

def test_eof_and_fixture_required():
    r=raw(b"")
    assert r.returncode==0 and r.stdout==r.stderr==b""
    r=subprocess.run([sys.executable,"-m","stream_helper_mcp"],capture_output=True,timeout=12)
    assert r.returncode!=0 and r.stdout==b""

def test_no_network_or_data_access(tmp_path):
    # Install audit guard in the child after import. Any attempted socket
    # connect/bind/getaddrinfo or path outside module/system resources stops.
    # We explicitly monitor real app-like file extensions and credential names.
    script=r'''
import sys
import anyio
from stream_helper_mcp.server import serve
def guard(event,args):
    if event in ("socket.connect","socket.bind","socket.getaddrinfo"):
        raise RuntimeError("NETWORK_DENIED")
    if event=="open" and args and isinstance(args[0],str):
        p=args[0].lower()
        if p.endswith((".db",".sqlite",".sqlite3",".ini",".token")) or any(x in p for x in ("credentials","accounts.json","secrets.json")):
            raise RuntimeError("DATA_ACCESS_DENIED")
async def checked():
    # Windows asyncio's own loopback self-pipe sockets are created while
    # initializing the event loop, before any application server code.
    sys.addaudithook(guard)
    await serve("both-play")
anyio.run(checked)
'''
    async def run():
        async with Client(params(cwd=str(tmp_path),extra=["-c",script]),mode="2026-07-28",read_timeout_seconds=10) as c:
            for name in NAMES:
                r=await c.call_tool(name,{"game":"iidx"})
                assert not r.is_error
    asyncio.run(run())
