"""MCP01–04, LIV01–02/06: real SDK child and synthetic v1 loopback peers."""
import asyncio
from contextlib import asynccontextmanager
from hashlib import sha256
import json
import sys
from time import perf_counter

from jsonschema import Draft202012Validator
from mcp import Client, StdioServerParameters
import pytest
from websockets.asyncio.server import serve

from live_samples import samples


ERAS = ["legacy", "2026-07-28"]
GAMES = ("iidx", "sdvx")
SUMMARY = ("get_status", "get_capabilities")
PLAY, RESULT = "get_current_play", "get_current_result"


class Peer:
    def __init__(self, game):
        self.game = game
        self.case = "play"
        self.paths = []
        self.opened = asyncio.Event()
        self.closed = asyncio.Event()
        self.connections = set()

    async def handle(self, ws):
        self.paths.append(ws.request.path)
        self.connections.add(ws)
        self.opened.set()
        try:
            if self.case == "disconnect":
                await ws.close(1011, "PRIVATE_CLOSE_REASON")
                return
            if self.case == "bad":
                await ws.send("PRIVATE_INVALID_PAYLOAD")
            elif self.case != "silent":
                rows = samples(self.game, self.case)
                # Every query sees a new synthetic producer session, not a
                # changed timestamp replayed under the same sequence.
                for row in rows:
                    row["session_id"] += f"-{len(self.paths)}"
                    if row["type"] in ws.request.path.split("=")[1].split(","):
                        await ws.send(json.dumps(row))
            await ws.wait_closed()
        finally:
            self.connections.discard(ws)
            self.closed.set()


@asynccontextmanager
async def peers():
    a, b = map(Peer, GAMES)
    async with (serve(a.handle, "127.0.0.1", 0) as left,
                serve(b.handle, "127.0.0.1", 0) as right):
        x, y = (s.sockets[0].getsockname()[1] for s in (left, right))
        assert not {x, y}.intersection({8769, 8770})
        args = ["-m", "stream_helper_mcp", "--live", "--iidx-port", str(x), "--sdvx-port", str(y)]
        yield a, b, args
    assert not a.connections and not b.connections


@asynccontextmanager
async def connect(era, args):
    params = StdioServerParameters(command=sys.executable, args=args, env={"PYTHONUTF8": "1"})
    async with Client(params, mode=era, read_timeout_seconds=15) as client:
        assert client.protocol_version == ("2025-11-25" if era == "legacy" else era)
        tools = (await client.list_tools()).tools
        assert len(tools) == 4 and {t.name for t in tools} == {*SUMMARY, PLAY, RESULT}
        for tool in tools:
            assert tool.annotations.read_only_hint
            assert "synthetic" not in tool.description.lower()
            assert tool.input_schema["required"] == ["game"]
            assert tool.input_schema["additionalProperties"] is False
        validators = {t.name: Draft202012Validator(t.output_schema) for t in tools}

        async def call(name, game):
            r = await client.call_tool(name, {"game": game})
            assert not r.is_error and len(r.content) == 1
            text = r.content[0].text
            assert "PRIVATE_" not in text and "synthetic" not in text.lower()
            body = r.structured_content
            assert json.loads(text) == body
            validators[name].validate(body)
            assert body["game"] == game and body["source_mode"] == "live"
            assert "UNAUTHENTICATED_LIVE" in body["warnings"]
            return body

        yield client, call


@pytest.mark.parametrize("era", ERAS)
def test_live_tools_and_rejections(era):
    async def run():
        async with peers() as (a, b, args), connect(era, args) as (client, call):
            for name in (*SUMMARY, PLAY, RESULT):
                for key in ("url", "port", "topics", "message", "path"):
                    r = await client.call_tool(name, {"game": "iidx", key: "PRIVATE_INPUT"})
                    assert r.is_error and r.content[0].text == "INVALID_INPUT"
                for invalid in [{}, {"game": True}, {"game": "other"}] + (
                    [{"game": "all"}] if name in (PLAY, RESULT) else []
                ):
                    r = await client.call_tool(name, invalid)
                    assert r.is_error and r.content[0].text == "INVALID_INPUT"
            r = await client.call_tool("save_replay", {"game": "sdvx"})
            assert r.is_error and r.content[0].text == "UNKNOWN_TOOL"
            assert not a.paths and not b.paths

            for name in SUMMARY:
                for game in GAMES:
                    row = (await call(name, game))["data"]
                    assert row["real_connection"] == "observed" and row["capture_ready"]
                    if name == "get_capabilities":
                        assert set(row["implemented"]) == {*SUMMARY, PLAY, RESULT}
                        assert row["source"] == "live_ws_v1"
                        assert set(row["available"]) == set(SUMMARY)
                        assert set(row["unconfirmed"]) == {PLAY, RESULT}
                assert (await call(name, "all"))["status"] == "observed"
            assert a.paths == b.paths == ["/api/v1?topics=screen"] * 4

            for peer in (a, b):
                data = (await call(PLAY, peer.game))["data"]
                assert data["active"] and data["freshness"] == "valid"
                assert data["scores"]["ex_score"] == (2165 if peer is a else 5432)
                assert data["selected_chart"] is None
                peer.case = "select"
                data = (await call(PLAY, peer.game))["data"]
                assert not data["active"] and data["scores"] is None
                assert data["selected_chart"]["title"] == "Sample"
            assert a.paths[4:] == b.paths[4:] == ["/api/v1?topics=screen,select,play,result"] * 2

            for a.case, b.case, status in (
                ("disconnect", "play", "partial"),
                ("play", "bad", "partial"),
                ("disconnect", "bad", "unavailable"),
            ):
                for name in SUMMARY:
                    out = await call(name, "all")
                    assert out["status"] == status
                    for peer, row in zip((a, b), out["data"]["games"], strict=True):
                        assert row["game"] == peer.game
                        assert row["data"]["real_connection"] == (
                            "observed" if peer.case == "play" else "unavailable")
            for game in GAMES:
                play = (await call(PLAY, game))["data"]
                assert play["scores"] is play["music"] is play["selected_chart"] is None
    asyncio.run(run())


@pytest.mark.parametrize("era", ERAS)
def test_live_result_oracle(era):
    async def run():
        async with peers() as (a, b, args), connect(era, args) as (_, call):
            for peer in (a, b):
                for case, expected in (
                    ("confirmed", "confirmed"), ("ambiguous", "unavailable"),
                    ("pending", "pending"), ("inactive", "inactive"),
                    ("disconnect", "unavailable"),
                ):
                    peer.case = case
                    start = perf_counter()
                    data = (await call(RESULT, peer.game))["data"]
                    print(era, peer.game, case, data["result_status"], round((perf_counter()-start)*1000, 1), "ms")
                    assert data["result_status"] == expected
                    if case == "disconnect":
                        assert data["reason"] == "GAME_UNAVAILABLE"
                    elif case == "ambiguous":
                        assert data["reason"] == "CURRENT_RESULT_AMBIGUOUS"
                    if expected == "confirmed":
                        key = [peer.game, f"demo-{peer.game}-1", f"demo-{peer.game}-2"]
                        encoded = json.dumps(key, separators=(",", ":")).encode()
                        assert data["play_ref"] == "play-" + sha256(encoded).hexdigest()[:24]
                        assert data["confirmation_sequence"] == 4
                        assert data["metrics"]["ex_score"] == (2165 if peer is a else 5432)
                        assert data["music"]["title"] == "Sample"
                        assert data["certainty"] == "observed_non_atomic"
                    else:
                        assert data["play_ref"] is data["metrics"] is data["previous"] is None
                        assert data["music"] is data["confirmation_sequence"] is None
    asyncio.run(run())


@pytest.mark.parametrize("era", ERAS)
def test_live_concurrent_cancel_and_recover(era):
    async def run():
        async with peers() as (a, b, args), connect(era, args) as (client, call):
            a.case = "silent"
            blocked = asyncio.create_task(call(PLAY, "iidx"))
            await asyncio.wait_for(a.opened.wait(), 5)
            busy = await client.call_tool(PLAY, {"game": "iidx"})
            assert busy.is_error and busy.content[0].text == "LIVE_BUSY"
            assert len(a.paths) == 1
            fast = await call("get_status", "sdvx")
            assert fast["status"] == "observed" and not blocked.done()
            blocked.cancel()
            with pytest.raises(asyncio.CancelledError):
                await blocked
            # The first peer must disappear on cancel, before its 1s receive timeout.
            await asyncio.wait_for(a.closed.wait(), 0.8)
            assert not a.connections
            a.case = "play"
            assert (await call(PLAY, "iidx"))["data"]["scores"]["ex_score"] == 2165

            b.case = "silent"
            async with asyncio.timeout(6):
                out = await call("get_status", "all")
            assert out["status"] == "partial"
            assert [r["status"] for r in out["data"]["games"]] == ["observed", "unavailable"]
            b.case = "play"
            assert (await call("get_status", "all"))["status"] == "observed"
    asyncio.run(run())


@pytest.mark.parametrize("era", ERAS)
def test_live_eof_while_observing(era):
    """Close actual stdin rather than relying on SDK client process termination."""
    async def run():
        async with peers() as (a, b, args):
            a.case = "silent"
            pipe = asyncio.subprocess.PIPE
            proc = await asyncio.create_subprocess_exec(sys.executable, *args, stdin=pipe, stdout=pipe, stderr=pipe)
            try:
                req = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                       "params": {"name": PLAY, "arguments": {"game": "iidx"}, "_meta": {
                           "io.modelcontextprotocol/protocolVersion": "2026-07-28",
                           "io.modelcontextprotocol/clientCapabilities": {},
                           "io.modelcontextprotocol/clientInfo": {"name": "probe", "version": "1"}}}}
                if era == "legacy":
                    del req["params"]["_meta"]
                    init = {"jsonrpc": "2.0", "method": "initialize", "id": 2,
                            "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                                       "clientInfo": {"name": "probe", "version": "1"}}}
                    proc.stdin.write(json.dumps(init).encode() + b"\n")
                    await proc.stdin.drain()
                    reply = json.loads(await asyncio.wait_for(proc.stdout.readline(), 25))
                    assert reply["result"]["protocolVersion"] == "2025-11-25"
                    proc.stdin.write(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
                b.case = "bad"
                bad = dict(req, id=3, params=dict(req["params"], arguments={"game": "sdvx"}))
                proc.stdin.write(json.dumps(bad).encode() + b"\n")
                await proc.stdin.drain()
                reply = await asyncio.wait_for(proc.stdout.readline(), 25)
                assert b"PRIVATE_" not in reply
                assert json.loads(reply)["result"]["structuredContent"]["status"] == "unavailable"
                proc.stdin.write(json.dumps(req).encode() + b"\n")
                await proc.stdin.drain()
                await asyncio.wait_for(a.opened.wait(), 25)
                proc.stdin.close()
                stdout, stderr = await asyncio.wait_for(proc.communicate(), 6)
                await asyncio.wait_for(a.closed.wait(), 2)
                assert proc.returncode == 0 and stderr == b""
                assert not a.connections and len(a.paths) == len(b.paths) == 1
                for line in stdout.splitlines():
                    assert json.loads(line)["id"] == 1
                    assert b"PRIVATE_" not in line
            finally:
                if proc.returncode is None:
                    proc.kill()
                    await proc.wait()
    asyncio.run(run())
