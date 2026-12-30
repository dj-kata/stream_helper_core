"""Only an explicitly selected synthetic fixture may be launched."""
import argparse
import sys

from .adapter import FIXTURES

class FixedParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "MCP_CLI_INVALID\n")

def main():
    parser=FixedParser(description="M1a synthetic-only read MCP over stdio; no real apps.")
    parser.add_argument("--fixture",required=True,choices=FIXTURES)
    args=parser.parse_args()
    import anyio
    from .server import serve
    try:
        anyio.run(serve,args.fixture)
    except KeyboardInterrupt:
        return 130
    except Exception:
        print("MCP_START_OR_TRANSPORT_FAILURE",file=sys.stderr)
        return 1
    return 0

if __name__=="__main__":
    raise SystemExit(main())
