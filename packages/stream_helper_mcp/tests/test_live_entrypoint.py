"""Entry-point boundaries, no implicit connection or stale response."""
import asyncio
import json

import pytest

from stream_helper_mcp.__main__ import parse
from stream_helper_mcp.live import LiveService
from stream_helper_mcp.server import LIVE_MODELS
from live_samples import samples


@pytest.mark.parametrize("args", [
    [], ["--live", "--fixture", "initial"], ["--fixture", "initial", "--sdvx-port", "4000"],
    ["--fixture", "initial", "--iidx-port", "55"], ["--liv"], ["--live", "--live"],
    ["--live", "--iidx-port", "8770"], ["--live", "--iidx-port=9", "--iidx-port=8"],
    ["--live", "--url", "PRIVATE_SENTINEL"],
    *[["--live", "--iidx-port", raw] for raw in ("-1", "0", "01", "+1", "1.0", " 3", "65536", "５")],
])
def test_no_implicit_live_configuration(args, capsys):
    with pytest.raises(SystemExit) as exc:
        parse(args)
    assert exc.value.code == 2
    assert capsys.readouterr() == ("", "MCP_CLI_INVALID\n")


def test_control_and_schema():
    assert parse(["--live"]) == (None, (8769, 8770))
    assert parse(["--live", "--iidx-port=1", "--sdvx-port=65535"]) == (None, (1, 65535))
    assert parse(["--fixture", "initial"]) == ("initial", None)
    for _, output, description in LIVE_MODELS.values():
        schema = json.dumps(output.model_json_schema(mode="serialization"))
        assert "synthetic" not in (description+schema).lower()


def test_concurrent_all_never_steals_or_reuses_a_frame():
    class Blocked:
        async def fetch(self, game, tool, *, on_play):
            row = samples(game, "play")
            if game == "iidx":
                started.set()
                await resume.wait()
                on_play()
                return row
            return row[:1]

    async def exercise():
        service = LiveService(Blocked())
        task = asyncio.create_task(service.call_live("get_current_play", "iidx"))
        await asyncio.wait_for(started.wait(), 1)
        both = await service.call_live("get_status", "all")
        assert both.status == "partial"
        assert both.data.games[0].data.reason == "LIVE_BUSY"
        resume.set()
        answer = await task
        assert answer.data.active and answer.data.play_ref.startswith("play-")
        assert "demo-" not in answer.model_dump_json()
        assert not service._frames and not service._busy

    started, resume = asyncio.Event(), asyncio.Event()
    asyncio.run(exercise())


def test_live_redirect_canary_never_reaches_stdio():
    import sys
    async def exercise():
        hits = []
        async def handler(reader, writer):
            try:
                hits.append((await reader.readuntil(b"\r\n\r\n")).split()[1])
                writer.write(b"HTTP/1.1 302 Found\r\nLocation: /PRIVATE_LOCATION\r\n"
                             b"Connection: close\r\nContent-Length: 0\r\n\r\n")
                await writer.drain()
            finally:
                writer.close()

        async with (await asyncio.start_server(handler, "127.0.0.1", 0) as a,
                    await asyncio.start_server(handler, "127.0.0.1", 0) as b):
            ports = [str(s.sockets[0].getsockname()[1]) for s in (a, b)]
            assert not set(ports).intersection(("8769", "8770"))
            pipe = asyncio.subprocess.PIPE
            proc = await asyncio.create_subprocess_exec(
                sys.executable, "-I", "-m", "stream_helper_mcp", "--live",
                "--iidx-port", ports[0], "--sdvx-port", ports[1],
                stdin=pipe, stdout=pipe, stderr=pipe)
            try:
                request = dict(jsonrpc="2.0", id=1, method="tools/call",
                               params={"name": "get_status", "arguments": {"game": "all"},
                                       "_meta": {"io.modelcontextprotocol/protocolVersion": "2026-07-28",
                                                 "io.modelcontextprotocol/clientCapabilities": {},
                                                 "io.modelcontextprotocol/clientInfo": {"name": "check", "version": "1"}}})
                proc.stdin.write(json.dumps(request).encode() + b"\n")
                await proc.stdin.drain()
                raw = await asyncio.wait_for(proc.stdout.readline(), 30)
                proc.stdin.close()
                extra, err = await asyncio.wait_for(proc.communicate(), 6)
                assert proc.returncode == 0 and not err and not extra
                assert b"PRIVATE_LOCATION" not in raw and b"127.0.0.1" not in raw
                result = json.loads(raw)["result"]["structuredContent"]
                assert result["source_mode"] == "live" and result["status"] == "unavailable"
                assert hits == [b"/api/v1?topics=screen"] * 2
            finally:
                if proc.returncode is None:
                    proc.kill()
                    await proc.wait()

    asyncio.run(exercise())
