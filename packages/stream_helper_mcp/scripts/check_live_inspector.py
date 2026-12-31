"""Run pinned Inspector CLI against disposable loopback fixtures, never real ports."""

import asyncio
import json
import os
import socket
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from jsonschema import Draft202012Validator
from websockets.asyncio.server import serve

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
from live_samples import samples

TOOLS = ("get_status", "get_capabilities", "get_current_play", "get_current_result")


def check(value):
    if not value:
        raise ValueError("inspection failed")


def port(server):
    n = server.sockets[0].getsockname()[1]
    check(n not in (8769, 8770))
    return str(n)


class Source:
    def __init__(self, game):
        self.game = game
        self.case = "play"
        self.visits = 0

    async def send(self, ws):
        self.visits += 1
        query = parse_qs(urlsplit(ws.request.path).query)
        topics = query["topics"][0].split(",")
        if self.case == "status":
            check("play" not in topics)
        for message in samples(self.game, "play" if self.case == "status" else self.case):
            if message["type"] in topics:
                await ws.send(json.dumps(message))
        await ws.wait_closed()


async def inspector(entry, era, ports, method, name=None, game=None):
    options = [] if not name else ["--tool-name", name, "--tool-arg", f"game={game}"]
    child = await asyncio.create_subprocess_exec(
        "node", str(entry), "--cli", "--protocol-era", era, "--method", method,
        *options, "--", sys.executable, "-I", "-m", "stream_helper_mcp", "--live",
        "--iidx-port", ports[0], "--sdvx-port", ports[1],
        env=dict(os.environ, MCP_INSPECTOR_SECRET_STORE="memory"),
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await asyncio.wait_for(child.communicate(), 30)
    finally:
        if child.returncode is None:
            child.kill()
            await child.wait()
    check(b"Traceback" not in err and b"127.0.0.1" not in err)
    row = json.loads(out)
    if name == "get_current_play" and game == "all":
        check(child.returncode == 5 and row["isError"])
        check(row["content"][0]["text"] == "INVALID_INPUT")
    else:
        check(child.returncode == 0 and not row.get("isError"))
    return row


async def run(entry, era):
    sources = [Source(game) for game in ("iidx", "sdvx")]
    async with (serve(sources[0].send, "127.0.0.1", 0) as a,
                serve(sources[1].send, "127.0.0.1", 0) as b):
        ports = (port(a), port(b))
        print(era, "synthetic IIDX/SDVX ports", *ports, flush=True)
        listing = await inspector(entry, era, ports, "tools/list")
        tools = {row["name"]: row for row in listing["tools"]}
        check(set(tools) == set(TOOLS) and len(listing["tools"]) == 4)
        check("synthetic" not in json.dumps(listing).lower())
        for row in tools.values():
            for key in ("inputSchema", "outputSchema"):
                Draft202012Validator.check_schema(row[key])
        print(era, "list/schema PASS", flush=True)

        async def verify(name, game, case, addresses=ports):
            for src in sources:
                src.case = case
            row = await inspector(entry, era, addresses, "tools/call", name, game)
            data = row["structuredContent"]
            check(len(row["content"]) == 1 and row["content"][0]["type"] == "text")
            check(json.loads(row["content"][0]["text"]) == data)
            Draft202012Validator(tools[name]["outputSchema"]).validate(data)
            check(data["source_mode"] == "live" and data["game"] == game)
            check("UNAUTHENTICATED_LIVE" in data["warnings"] and "synthetic" not in json.dumps(data).lower())
            check(data["status"] == ("partial" if addresses != ports else "observed"))
            payload = data["data"]
            if game == "all":
                observations = {r["game"]: r["data"]["real_connection"] for r in payload["games"]}
                check(observations == {"iidx": "observed", "sdvx": "unavailable"})
            elif case == "play":
                check(payload["scores"]["ex_score"] == (2165 if game == "iidx" else 5432))
                check(payload["freshness"] == "valid")
            elif case == "confirmed":
                check(payload["result_status"] == "confirmed" and payload["certainty"] == "observed_non_atomic")
            else:
                check(payload["real_connection"] == "observed")
            print(era, name, game, data["status"], "PASS", flush=True)

        for game in ("iidx", "sdvx"):
            for name, case in zip(TOOLS, ("status", "status", "play", "confirmed"), strict=True):
                await verify(name, game, case)
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as stopped:
            stopped.bind(("127.0.0.1", 0))  # Hold the address without listening.
            refused = stopped.getsockname()[1]
            check(refused not in (8769, 8770))
            for name in TOOLS[:2]:
                await verify(name, "all", "status", (ports[0], str(refused)))
        visits = [s.visits for s in sources]
        check(visits == [6, 4])
        await inspector(entry, era, ports, "tools/call", "get_current_play", "all")
        check(visits == [s.visits for s in sources])
        print(era, "invalid input PASS; 12/12 incl list", flush=True)


async def main():
    package = Path(sys.argv[1]).resolve() / "node_modules/@modelcontextprotocol/inspector"
    meta = json.loads((package / "package.json").read_text(encoding="utf-8"))
    check(meta["version"] == "2.21.0")
    for era in ("legacy", "modern"):
        await run(package / meta["bin"]["mcp-inspector"], era)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception:
        sys.exit("INSPECTOR_CHECK_FAILED")
