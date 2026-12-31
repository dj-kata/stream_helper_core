"""R1: exercise the production dial path against OS-assigned loopback ports."""
import asyncio
from contextlib import asynccontextmanager
import json
import logging
import socket
from unittest.mock import patch

import pytest
from websockets.asyncio.server import serve
from websockets.utils import accept_key

from stream_helper_mcp import transport as t
from live_samples import samples

HOST = "127.0.0.1"
MARK = "REDIRECT_CANARY"
SCREEN = "/api/v1?topics=screen"
ROW = '{"type":"screen","data":{}}'


def port(server):
    number = server.sockets[0].getsockname()[1]
    assert number not in (8769, 8770)
    return number


@asynccontextmanager
async def audited(a, b):
    loop = asyncio.get_running_loop()
    original = loop.sock_connect
    dials, sockets, dns = [], [], []

    async def dial(sock, address):
        dials.append(address)
        sockets.append(sock)
        if address not in ((HOST, a), (HOST, b)):
            raise AssertionError("unexpected dial")
        return await original(sock, address)

    def reject(*args, **kwargs):
        dns.append(True)
        raise AssertionError("unexpected resolver")

    proxy = f"http://{HOST}:{b}"
    with (patch.object(loop, "sock_connect", dial),
          patch.object(loop, "getaddrinfo", reject),
          patch.object(socket, "getaddrinfo", reject),
          patch.dict("os.environ", {"ws_proxy": proxy, "http_proxy": proxy,
                                    "no_proxy": "", "NO_PROXY": "", "ALL_PROXY": proxy})):
        yield dials
    await asyncio.sleep(0)
    assert not dns
    assert all(s.fileno() == -1 for s in sockets)


def test_redirect_matrix(caplog, capsys):
    async def exercise():
        gets, accepts = [[], []], [0, 0]

        async def handle(reader, writer):
            idx = int(writer.get_extra_info("sockname")[1] == b)
            accepts[idx] += 1
            try:
                header = await reader.readuntil(b"\r\n\r\n")
                gets[idx].append(header.split()[1].decode())
                writer.write(response)
                await writer.drain()
            finally:
                writer.close()
                await writer.wait_closed()

        async with (await asyncio.start_server(handle, HOST, 0) as server_a,
                    await asyncio.start_server(handle, HOST, 0) as server_b):
            a, b = port(server_a), port(server_b)
            client = t.Transport(a, b)
            target = f"ws://{HOST}:{b}/{MARK}"
            cases = [(n, [target]) for n in (300, 301, 302, 303, 307, 308)]
            cases += [(302, locs) for locs in (
                [f"ws://{HOST}:{a}/{MARK}"], ["/" + MARK], ["../" + MARK],
                [SCREEN], [], ["ws://["], [target, target], ["file:///" + MARK],
                ["wss://example.invalid/" + MARK], ["ws://example.invalid/" + MARK],
                ["http://example.invalid/" + MARK],
            )]
            for number, locations in cases:
                headers = "".join(f"Location: {v}\r\n" for v in locations)
                response = (f"HTTP/1.1 {number} {MARK}\r\n{headers}"
                            "Content-Length: 0\r\nConnection: close\r\n\r\n").encode()
                async with audited(a, b) as dials:
                    with pytest.raises(t.TransportError, match="^LIVE_UNAVAILABLE$") as exc:
                        await client.fetch("iidx", "get_status")
                    assert exc.value.__context__ is None
                assert dials == [(HOST, a)]
                assert accepts == [1, 0]
                assert gets == [[SCREEN], []]
                gets[0].clear()
                accepts[0] = 0
            with patch.object(t.websockets, "__version__", "other"):
                async with audited(a, b) as dials:
                    with pytest.raises(t.TransportError):
                        await client.fetch("iidx", "get_status")
                assert dials == [] and accepts == [0, 0]

    caplog.set_level(logging.DEBUG)
    asyncio.run(exercise())
    assert MARK not in caplog.text + capsys.readouterr().err


@pytest.mark.parametrize("bad", [True, False, None, 1.0, 0, -1, 65536, "1", "01", 1234])
def test_invalid_ports(bad):
    with pytest.raises(ValueError):
        t.Transport(bad, 1234)


def test_no_fallback():
    async def exercise():
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as bound:
            bound.bind((HOST, 0))  # not listening
            a = bound.getsockname()[1]
            assert a not in (8769, 8770)
            async with audited(a, 1) as dials:
                api = t.Transport(a, 1)
                for game, name in (("all", "get_status"), ("sdvx", MARK), ("iidx", "get_status")):
                    with pytest.raises(t.TransportError):
                        await api.fetch(game, name)
            assert dials == [(HOST, a)]

    asyncio.run(exercise())


@pytest.mark.parametrize("tool", ["get_status", "get_capabilities", "get_current_play", "get_current_result"])
@pytest.mark.parametrize("game", ["iidx", "sdvx"])
def test_success(game, tool):
    async def exercise():
        rows = samples(game, "confirmed")
        path = SCREEN
        if tool in ("get_status", "get_capabilities"):
            rows = rows[:1]
        else:
            path += ",select,play,result"
        requests, messages, observations = [], [], []

        async def send(ws):
            requests.append((ws.request.path, ws.request.headers.get("Origin")))
            for row in rows:
                await ws.send(json.dumps(row))
            async for message in ws:
                messages.append(message)

        async with serve(send, HOST, 0) as server:
            a = port(server)
            async with audited(a, 1) as dials:
                client = t.Transport(a, 1) if game == "iidx" else t.Transport(1, a)
                assert await client.fetch(game, tool, on_play=lambda: observations.append(1)) == rows
            assert dials == [(HOST, a)]
            assert observations == ([1] if len(rows) == 4 else [])
        assert requests == [(path, None)] and messages == []

    asyncio.run(exercise())


@pytest.mark.parametrize("payload", [
    b"binary", ROW.replace("{}", '{"v":NaN}'), ROW.replace("{}", '{"v":1e999}'),
    ROW.replace("{}", '{"x":1,"x":1}'), ROW.replace("{}", '{"x":"\\udfff"}'),
    ROW.replace("{}", '{"x":"' + "a"*1025 + '"}'), ROW.replace("{}", "["*14 + "]"*14),
    " " * 16384 + ROW, ROW.replace("screen", "select"), "not-json",
    [ROW] + [""]*33,
], ids=["binary", "nan", "infinite", "duplicate", "surrogate", "long", "deep", "size",
        "wrong-topic", "syntax", "fragments"])
def test_reject(payload):
    async def exercise():
        async def send(ws):
            await ws.send(payload)
            await ws.wait_closed()

        async with serve(send, HOST, 0) as server:
            with pytest.raises(t.TransportError):
                await t.Transport(port(server), 1).fetch("iidx", "get_status")

    asyncio.run(exercise())


@pytest.mark.parametrize("stage", ["dial", "handshake", "receive", "closing"])
@pytest.mark.parametrize("failure", ["timeout", "cancel", "abort"])
def test_interrupted(stage, failure):
    async def exercise():
        ready, done = asyncio.Event(), asyncio.Event()

        async def peer(reader, writer):
            try:
                head = await reader.readuntil(b"\r\n\r\n")
                if stage != "handshake":
                    key = head.split(b"Sec-WebSocket-Key: ")[1].split(b"\r\n")[0].decode()
                    writer.write(("HTTP/1.1 101 Switching Protocols\r\n"
                                  "Connection: Upgrade\r\nUpgrade: websocket\r\n"
                                  f"Sec-WebSocket-Accept: {accept_key(key)}\r\n\r\n").encode())
                    if stage == "closing":
                        writer.write(bytes([0x81, len(ROW)]) + ROW.encode())
                        await reader.readexactly(2)
                ready.set()
                if failure != "abort":
                    await reader.read()
            except ConnectionError:
                pass
            finally:
                writer.close()
                done.set()

        async def stall(*args):
            ready.set()
            if failure == "abort":
                raise OSError(MARK)
            await asyncio.Future()

        # On Windows the Proactor re-arms accept with a new task for
        # every connection. Compare outside the listener lifetime rather
        # than mistaking its next accept for a leaked client task.
        before = asyncio.all_tasks()
        async with await asyncio.start_server(peer, HOST, 0) as server:
            a = port(server)
            api = t.Transport(a, 1)
            loop = asyncio.get_running_loop()
            async with audited(a, 1):
                limit = 0.25 if failure == "timeout" else 2.0
                with (patch.object(loop, "sock_connect", stall if stage == "dial" else loop.sock_connect),
                      patch.multiple(t, _CONNECT=limit, _OBSERVE=limit, _CLOSE=limit)):
                    task = asyncio.create_task(api.fetch("iidx", "get_status"))
                    await asyncio.wait_for(ready.wait(), 3)
                    if failure == "cancel":
                        task.cancel()
                    with pytest.raises(asyncio.CancelledError if failure == "cancel" else t.TransportError):
                        await task
                    if stage != "dial":
                        await asyncio.wait_for(done.wait(), 3)
        async with asyncio.timeout(1):
            while not asyncio.all_tasks() <= before:
                await asyncio.sleep(0.01)
        assert asyncio.all_tasks() <= before
        assert api._active == 0

    asyncio.run(exercise())


@pytest.mark.parametrize("case", ["utf8", "aggregate", "count", "early_close"])
def test_wire_limits(case):
    async def exercise():
        async def peer(ws):
            if case == "utf8":
                await ws.send(b"\xff", text=True)
            elif case == "early_close":
                await ws.send(ROW)
            else:
                row = ROW if case == "count" else ROW + " " * 15000
                for _ in range(33 if case == "count" else 5):
                    await ws.send(row)
                await ws.wait_closed()

        async with serve(peer, HOST, 0) as server:
            with pytest.raises(t.TransportError):
                await t.Transport(port(server), 1).fetch("iidx", "get_current_play")

    asyncio.run(exercise())


def test_transition_and_parallel_cap():
    async def exercise():
        two, go = asyncio.Event(), asyncio.Event()
        accepted = []
        before = samples("iidx", "play")
        after = samples("iidx", "confirmed")

        async def peer(ws):
            accepted.append(1)
            for row in before:
                await ws.send(json.dumps(row))
            if len(accepted) == 2:
                two.set()
            await go.wait()
            for row in after:
                await ws.send(json.dumps(row))
            await ws.wait_closed()

        async with serve(peer, HOST, 0) as server:
            api = t.Transport(port(server), 1)
            calls = asyncio.gather(*(api.fetch("iidx", "get_current_result") for _ in range(2)))
            await asyncio.wait_for(two.wait(), 3)
            try:
                with pytest.raises(t.TransportError):
                    await api.fetch("iidx", "get_status")
            finally:
                go.set()
            assert await calls == [before + after] * 2
            assert len(accepted) == 2

    asyncio.run(exercise())
