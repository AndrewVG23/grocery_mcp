"""CLI entry point for stdio or combined HTTP service."""
from __future__ import annotations

import argparse
import os
import sys

from grocery_mcp.config import public_base_url


def _prepare_local_links(argv: list[str] | None = None) -> None:
    """Checkout links on this machine stay on this machine."""
    if public_base_url():
        return
    args = list(sys.argv[1:] if argv is None else argv)
    if "--http" not in args:
        return
    host = os.environ.get("MCP_HOST", "127.0.0.1")
    port = os.environ.get("PORT", "8080")
    if "--host" in args:
        host = args[args.index("--host") + 1]
    if "--port" in args:
        port = args[args.index("--port") + 1]
    if host in {"127.0.0.1", "localhost", "::1"}:
        os.environ["GROCERY_LINK_HOST"] = f"http://{host}:{port}"


_prepare_local_links()

from grocery_mcp.mcp_server import mcp


def main() -> None:
    parser = argparse.ArgumentParser(prog="grocery-mcp")
    parser.add_argument("--http", action="store_true", help="serve MCP and REST over HTTP")
    parser.add_argument("--host", default=os.environ.get("MCP_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8080")))
    args = parser.parse_args()

    if args.http:
        import uvicorn

        if not public_base_url() and args.host in {"127.0.0.1", "localhost", "::1"}:
            os.environ["GROCERY_LINK_HOST"] = f"http://{args.host}:{args.port}"
        uvicorn.run("grocery_mcp.app:app", host=args.host, port=args.port)
    else:
        mcp.run()


if __name__ == "__main__":
    main()
