"""The server as a web app: MCP at /mcp (stateless Streamable HTTP) and a health check at /healthz."""

from collections.abc import Sequence
from typing import Any

from mcp.server import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse

# Host headers always accepted. A request naming any other host is refused (DNS rebinding defence).
LOCAL_HOSTS = ("127.0.0.1:*", "localhost:*", "[::1]:*")


def create_http_app(mcp: MCPServer[Any], extra_hosts: Sequence[str] = ()) -> Starlette:
    """Wrap the server in a web app.

    Stateless: no sessions, so any copy of the server can answer any request (load balancing, scaling).
    DNS rebinding protection is always on: only requests addressed to localhost or to `extra_hosts`
    (for example "mcp.example.com") are accepted, so a web page in a browser can't reach the server.
    """
    origins = [f"http://{host}" for host in LOCAL_HOSTS] + [f"https://{host}" for host in extra_hosts]
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=[*LOCAL_HOSTS, *extra_hosts],
        allowed_origins=origins,
    )
    app = mcp.streamable_http_app(stateless_http=True, transport_security=security)
    app.add_route("/healthz", _healthz, methods=["GET"])
    return app


async def _healthz(request: Request) -> JSONResponse:
    """Liveness check for Docker and load balancers. Deliberately does not call FreightLens."""
    return JSONResponse({"status": "ok"})
