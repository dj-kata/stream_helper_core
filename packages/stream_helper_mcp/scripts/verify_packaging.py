"""Build both wheels, install into distinct temporary environments, and exercise stdio.

Run from any directory with uv and Python 3.12 available. No application or OBS
connection is used; the installed MCP executable is started in a new process.
"""
from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import zipfile
from email.parser import BytesParser
from email.policy import default

PACKAGE = Path(__file__).resolve().parents[1]
CORE = PACKAGE.parents[1]
EXTRAS = "image,qt,audio,updates,websocket,obs"


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def run(*args: str, cwd: Path, env: dict[str, str]) -> None:
    # Paths and installed versions are ordinary build diagnostics, not secrets.
    print(f"+ {Path(args[0]).name} {args[1]}", flush=True)
    subprocess.run(args, cwd=cwd, env=env, check=True, timeout=900)


def executable(directory: Path, name: str) -> Path:
    return directory / ("Scripts" if os.name == "nt" else "bin") / (
        name + ".exe" if os.name == "nt" else name
    )


def build(source: Path, out: Path, cwd: Path, env: dict[str, str]) -> Path:
    run(
        "uv", "build", "--wheel", "--python", sys.executable,
        "--out-dir", str(out), str(source), cwd=cwd, env=env,
    )
    wheels = list(out.glob("*.whl"))
    require(len(wheels) == 1, "expected exactly one wheel")
    wheel = wheels[0]
    print(f"{wheel.name} sha256={hashlib.sha256(wheel.read_bytes()).hexdigest()}")
    return wheel


def inspect_wheel(wheel: Path, own: str, excluded: str) -> None:
    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
        require(archive.testzip() is None, "bad wheel CRC")
        require(any(n.startswith(own + "/") for n in names), "package missing")
        require(not any(n.startswith(excluded) for n in names), "cross-package leak")
        require(not any(".venv/" in n or "__pycache__/" in n for n in names),
                "environment or cache included")
        metadata_files = [n for n in names if n.endswith(".dist-info/METADATA")]
        require(len(metadata_files) == 1, "wheel metadata invalid")
        metadata = BytesParser(policy=default).parsebytes(archive.read(metadata_files[0]))
        requirements = metadata.get_all("Requires-Dist", [])
        if own == "stream_helper_core":
            require(not any(r.lower().startswith(("mcp", "stream-helper-mcp"))
                            for r in requirements), "MCP dependency in core metadata")
            require(metadata["Requires-Python"] == ">=3.11", "core Python floor changed")
        else:
            require(any(r.startswith("mcp==2.4.1") for r in requirements),
                    "MCP SDK pin missing")
            require(any(r.startswith("websockets==16.0") for r in requirements),
                    "WebSocket pin missing")
            require(not any(r.startswith("stream-helper-core") for r in requirements),
                    "MCP package depends on core")
        print(f"{own} wheel: files={len(names)}; dependency separation OK")


def check_core(core_wheel: Path, tmp: Path, env: dict[str, str], regression: bool) -> None:
    core_env = tmp / "core-env"
    run("uv", "venv", "--python", sys.executable, str(core_env), cwd=tmp, env=env)
    python = str(executable(core_env, "python"))
    run("uv", "pip", "install", "--python", python, "--no-deps", str(core_wheel),
        cwd=tmp, env=env)
    run(python, "-I", "-c", """
import importlib.util
from importlib.metadata import version
from pathlib import Path
import sys
import stream_helper_core
assert Path(stream_helper_core.__file__).is_relative_to(Path(sys.prefix))
assert importlib.util.find_spec('mcp') is None
assert importlib.util.find_spec('stream_helper_mcp') is None
print('Core standalone import; SDK absent; version', version('stream-helper-core'))
""", cwd=tmp, env=env)
    if regression:
        # Existing core optional features, not the MCP environment. Native Spout
        # and real devices are intentionally excluded; synthetic preflight tests run.
        run("uv", "pip", "install", "--python", python,
            f"{core_wheel}[{EXTRAS}]", cwd=tmp, env=env)
        run(python, "-I", "-m", "unittest", "discover", "-s", str(CORE / "tests"), "-v",
            cwd=tmp, env=env)


def check_mcp(wheel: Path, tmp: Path, env: dict[str, str]) -> None:
    mcp_env = tmp / "mcp-env"
    lock = PACKAGE / "uv.lock"
    lock_before = hashlib.sha256(lock.read_bytes()).digest()
    # Locked production dependencies only. Install the built non-editable wheel
    # afterwards, so an accidental import from src/ cannot satisfy the test.
    mcp_env_vars = dict(env, UV_PROJECT_ENVIRONMENT=str(mcp_env))
    run("uv", "sync", "--project", str(PACKAGE), "--locked", "--no-dev",
        "--no-install-project", "--python", sys.executable, cwd=tmp, env=mcp_env_vars)
    python = str(executable(mcp_env, "python"))
    entry = str(executable(mcp_env, "stream-helper-mcp"))
    run("uv", "pip", "install", "--python", python, "--no-deps", str(wheel),
        cwd=tmp, env=env)
    run("uv", "pip", "check", "--python", python, cwd=tmp, env=env)
    run(python, "-I", "-c", """
import importlib.util
from importlib.metadata import version
from pathlib import Path
import sys
import stream_helper_mcp
assert Path(stream_helper_mcp.__file__).is_relative_to(Path(sys.prefix))
assert importlib.util.find_spec('stream_helper_core') is None
assert importlib.util.find_spec('pytest') is None
assert version('mcp') == '2.4.1'
assert version('websockets') == '16.0'
from stream_helper_mcp.live import LiveService
from stream_helper_mcp.transport import Transport
LiveService(Transport())  # construct only; no connection
print('MCP standalone import; core/dev dependencies absent; SDK 2.4.1')
""", cwd=tmp, env=env)
    run(entry, "--help", cwd=tmp, env=env)
    smoke = r"""
import asyncio
import sys
from mcp import Client, StdioServerParameters
from pathlib import Path

async def main():
    server = StdioServerParameters(
        command=sys.argv[1],
        args=['--fixture', 'iidx-dp-play'],
        cwd=Path.cwd(),
        encoding_error_handler='strict',
    )
    expected_tools = {'get_status', 'get_capabilities', 'get_current_play', 'get_current_result'}
    for mode, expected_version in [('legacy', '2025-11-25'), ('auto', '2026-07-28')]:
        async with Client(server, mode=mode, read_timeout_seconds=10) as client:
            assert client.protocol_version == expected_version, client.protocol_version
            listed = await client.list_tools()
            assert len(listed.tools) == 4
            assert {tool.name for tool in listed.tools} == expected_tools
            result = await client.call_tool('get_status', {'game': 'iidx'})
            assert not result.is_error
            assert result.structured_content is not None
            assert result.structured_content['source_mode'] == 'synthetic'
            assert result.structured_content['game'] == 'iidx'
            print('Clean wheel stdio entry point:', mode, client.protocol_version, 'PASS')

    from websockets.asyncio.server import serve
    import json
    async def screen(ws):
        assert ws.request.path == '/api/v1?topics=screen'
        await ws.send(json.dumps(dict(version=1, type='screen', timestamp_ms=1,
            sequence=1, session_id='demo', play_id=None,
            data=dict(mode='init', capture_ready=False, layout=None))))
        await ws.wait_closed()

    async with serve(screen, '127.0.0.1', 0) as a, serve(screen, '127.0.0.1', 0) as b:
        x, y = (str(s.sockets[0].getsockname()[1]) for s in (a,b))
        assert not {x,y}.intersection(('8769','8770'))
        live = StdioServerParameters(command=sys.argv[1], cwd=Path.cwd(),
            args=['--live','--iidx-port',x,'--sdvx-port',y])
        for mode in ('legacy', 'auto'):
            async with Client(live, mode=mode, read_timeout_seconds=10) as client:
                result = await client.call_tool('get_status', {'game':'iidx'})
                assert not result.is_error
                body = result.structured_content
                assert body['source_mode'] == 'live' and body['status'] == 'observed'
                assert body['data']['capture_ready'] is False
                print('Clean live wheel loopback:', mode, 'PASS')

asyncio.run(main())
"""
    run(python, "-I", "-c", smoke, entry, cwd=tmp, env=env)
    require(hashlib.sha256(lock.read_bytes()).digest() == lock_before, "lockfile changed")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--core-regression", action="store_true",
                        help="also run core tests with optional feature dependencies")
    options = parser.parse_args()
    require(sys.version_info[:2] == (3, 12), "Python 3.12 required")
    with TemporaryDirectory(prefix="mcp wheel validation ") as folder:
        tmp = Path(folder)
        env = dict(os.environ, PYTHONUTF8="1", QT_QPA_PLATFORM="offscreen",
                   UV_PYTHON_DOWNLOADS="never")
        env.setdefault("UV_CACHE_DIR", str(tmp / "uv-cache"))
        # Never use an activated development environment or cwd/PYTHONPATH
        # when checking imports. All subprocesses take explicit interpreters.
        for key in ("VIRTUAL_ENV", "PYTHONPATH", "PYTHONHOME", "UV_PROJECT_ENVIRONMENT"):
            env.pop(key, None)
        core_wheel = build(CORE, tmp / "core-wheel", tmp, env)
        mcp_wheel = build(PACKAGE, tmp / "mcp-wheel", tmp, env)
        inspect_wheel(core_wheel, "stream_helper_core", "stream_helper_mcp")
        inspect_wheel(mcp_wheel, "stream_helper_mcp", "stream_helper_core")
        check_core(core_wheel, tmp, env, options.core_regression)
        check_mcp(mcp_wheel, tmp, env)
    print("Wheel isolation and clean-install smoke PASS")


if __name__ == "__main__":
    main()
