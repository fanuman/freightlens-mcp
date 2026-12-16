"""The `freightlens-mcp` command: read the settings, build the server, and serve it over stdio or HTTP."""

import argparse
import logging
import os
import sys
from collections.abc import Sequence

import uvicorn

from freightlens_mcp.auth import AuthConfig, AuthConfigError
from freightlens_mcp.client import FreightLensClient, FreightLensError, Settings
from freightlens_mcp.http_app import create_http_app
from freightlens_mcp.server import create_server


def main(argv: Sequence[str] | None = None) -> None:
    """Entry point for the `freightlens-mcp` command.

    stdio (default): for hosts that start the server themselves, such as Claude Desktop.
    --transport http: runs as a web service at http://HOST:PORT/mcp. Settings can also come from the
    environment or .env: MCP_TRANSPORT, MCP_HOST, MCP_PORT and MCP_ALLOWED_HOSTS (comma-separated).
    HTTP also needs KEYCLOAK_ISSUER and MCP_RESOURCE_URL, so that every request must carry a token.
    """
    args = _parse_args(argv)
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one INFO line per request is noise in a host log
    try:
        settings = Settings.from_env()  # also loads .env, so the MCP_* values below can live there too
    except FreightLensError as exc:
        sys.exit(f"freightlens-mcp: {exc}")  # goes to stderr, which the host writes to its log

    transport = args.transport or os.getenv("MCP_TRANSPORT", "stdio")
    auth = _auth_config() if transport == "http" else None  # stdio: the host starts us as the user
    with FreightLensClient(settings) as client:
        server = create_server(client, auth)
        if transport == "stdio":
            server.run()
            return
        host = args.host or os.getenv("MCP_HOST", "127.0.0.1")
        port = args.port or int(os.getenv("MCP_PORT", "8765"))
        extra_hosts = [h.strip() for h in os.getenv("MCP_ALLOWED_HOSTS", "").split(",") if h.strip()]
        uvicorn.run(create_http_app(server, extra_hosts), host=host, port=port)


def _auth_config() -> AuthConfig | None:
    """Over HTTP anyone who can reach the server could call it, so it refuses to start without auth settings.

    MCP_AUTH=none turns the checks off on purpose: for a quick local try or the CI health check, never for
    a server that others can reach.
    """
    if os.getenv("MCP_AUTH", "").strip().lower() == "none":
        logging.getLogger(__name__).warning("MCP_AUTH=none: requests are accepted without a token.")
        return None
    try:
        return AuthConfig.from_env()
    except AuthConfigError as exc:
        sys.exit(f"freightlens-mcp: {exc} To run without auth on purpose, set MCP_AUTH=none.")


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="freightlens-mcp", description="MCP server for FreightLens.")
    parser.add_argument("--transport", choices=["stdio", "http"], help="default: stdio, or MCP_TRANSPORT")
    parser.add_argument("--host", help="HTTP only. Address to listen on (default 127.0.0.1, or MCP_HOST)")
    parser.add_argument("--port", type=int, help="HTTP only. Port to listen on (default 8765, or MCP_PORT)")
    return parser.parse_args(argv)
