"""Tests for the HTTP transport: a real uvicorn server on a free port, a real MCP client over HTTP.

FreightLens is still faked, so the tests need no API or database, but every MCP message really
travels over HTTP, the way it will from a remote host.
"""

import socket
import threading
import time
from collections.abc import Iterator

import httpx
import pytest
import uvicorn
from mcp import Client

from freightlens_mcp.client import FreightLensClient, Settings
from freightlens_mcp.http_app import create_http_app
from freightlens_mcp.server import create_server

SETTINGS = Settings(api_url="http://freightlens.test", email="ops@example.com", password="s3cret")
SUMMARY = {
    "id": "afa3e997-974a-4998-adfa-d41ec9c53bf7",
    "filename": "invoice.pdf",
    "doc_type": "invoice",
    "status": "processed",
    "created_at": "2026-10-23T13:56:06Z",
}
EXTRA_HOST = "mcp.example.com"


def fake_freightlens(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/auth/login":
        return httpx.Response(200, json={"access_token": "t1"})
    if request.url.path == "/documents":
        return httpx.Response(200, json=[SUMMARY])
    return httpx.Response(404, json={"detail": "Not found"})


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    """Run the real web app with uvicorn in a background thread, once for all tests in this file."""
    with FreightLensClient(SETTINGS, transport=httpx.MockTransport(fake_freightlens)) as freightlens:
        app = create_http_app(create_server(freightlens), extra_hosts=[EXTRA_HOST])
        port = _free_port()
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        deadline = time.monotonic() + 10
        while not server.started:
            if time.monotonic() > deadline:
                raise RuntimeError("the test server did not start")
            time.sleep(0.05)
        yield f"http://127.0.0.1:{port}"
        server.should_exit = True
        thread.join(timeout=10)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_health_check_answers(base_url: str) -> None:
    response = httpx.get(f"{base_url}/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.anyio
async def test_mcp_works_over_http(base_url: str) -> None:
    async with Client(f"{base_url}/mcp") as client:
        tools = {tool.name for tool in (await client.list_tools()).tools}
        result = await client.call_tool("list_documents", {"limit": 5})

    assert tools == {"list_documents", "get_document", "reconcile_invoice"}
    assert result.structured_content["count"] == 1


def test_unknown_host_is_refused(base_url: str) -> None:
    response = httpx.post(
        f"{base_url}/mcp", headers={"Host": "evil.example", "Content-Type": "application/json"}, content="{}"
    )

    assert response.status_code == 421


def test_allowed_extra_host_passes_the_host_check(base_url: str) -> None:
    response = httpx.post(
        f"{base_url}/mcp", headers={"Host": EXTRA_HOST, "Content-Type": "application/json"}, content="{}"
    )

    assert response.status_code != 421  # the body is not a valid MCP request, but the host was accepted


def test_old_style_clients_get_no_session(base_url: str) -> None:
    initialize = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-11-25",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "1.0"},
        },
    }
    response = httpx.post(
        f"{base_url}/mcp",
        json=initialize,
        headers={"Accept": "application/json, text/event-stream"},
        timeout=10,
    )

    assert response.status_code == 200
    assert "mcp-session-id" not in response.headers  # stateless: any copy of the server can answer next time
