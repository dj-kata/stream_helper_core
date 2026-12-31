"""Explicit fixture or fixed IPv4 Live API v1 mode."""
import argparse
import re
import sys

from .adapter import FIXTURES


class FixedParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "MCP_CLI_INVALID\n")


def port(value):
    if not re.fullmatch("[1-9][0-9]{0,4}", value) or int(value) > 65535:
        raise ValueError()
    return int(value)


def parse(argv):
    parser = FixedParser(description="Read-only MCP over stdio", allow_abbrev=False)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--fixture", choices=FIXTURES)
    modes.add_argument("--live", action="store_true", help="Unauthenticated IPv4 loopback v1")
    parser.add_argument("--iidx-port", type=port)
    parser.add_argument("--sdvx-port", type=port)
    flags = [arg.partition("=")[0] for arg in argv if arg.startswith("--")]
    if len(set(flags)) != len(flags):
        parser.error("duplicate")
    args = parser.parse_args(argv)
    if not args.live:
        if args.iidx_port is not None or args.sdvx_port is not None:
            parser.error("fixture ports")
        return args.fixture, None
    ports = (args.iidx_port or 8769, args.sdvx_port or 8770)
    if ports[0] == ports[1]:
        parser.error("port collision")
    return None, ports


def main():
    fixture, ports = parse(sys.argv[1:])
    try:
        import anyio
        from .server import serve
        anyio.run(serve, fixture, ports)
    except KeyboardInterrupt:
        return 130
    except Exception:
        print("MCP_START_OR_TRANSPORT_FAILURE", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
