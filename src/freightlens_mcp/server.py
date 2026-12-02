"""The FreightLens MCP server: three tools, one resource template and one prompt, over stdio or HTTP.

Every tool calls the FreightLens API through `FreightLensClient` and returns a view from `views.py`, so the
model only reads results that FreightLens's code computed. Reviewing a document (approve, correct, reject)
is deliberately not offered: that is a human decision with an audit trail.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Annotated

import uvicorn
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ResourceError, ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import Field
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse

from freightlens_mcp import views
from freightlens_mcp.client import FreightLensClient, FreightLensError, Settings

INSTRUCTIONS = """\
FreightLens checks freight invoices against carrier quotes.
- Every amount is computed by FreightLens code. Quote the 'display' strings;
  never add, convert or recompute money.
- Typical flow: list_documents, then get_document, then reconcile_invoice for an invoice.
- Approving, correcting or rejecting a document under review is a human decision and is not available here.
"""

DocumentId = Annotated[str, Field(description="The document's id (a UUID), as returned by list_documents.")]
Limit = Annotated[int, Field(ge=1, le=100, description="How many of the newest documents to return.")]

READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)

# Host headers always accepted over HTTP. A request naming any other host is refused (DNS rebinding defence).
LOCAL_HOSTS = ("127.0.0.1:*", "localhost:*", "[::1]:*")


def create_server(client: FreightLensClient) -> MCPServer:
    """Build the server around a client. Tests pass a client that talks to a fake API."""
    mcp = MCPServer(name="freightlens", instructions=INSTRUCTIONS)

    @mcp.tool(title="List documents", annotations=READ_ONLY)
    def list_documents(limit: Limit = 20) -> views.DocumentList:
        """List the newest quotes and invoices with their type and status. Start here to find document ids."""
        with _tool_errors():
            return views.document_list(client.list_documents(limit))

    @mcp.tool(title="Get document", annotations=READ_ONLY)
    def get_document(document_id: DocumentId) -> views.DocumentView:
        """Show what FreightLens read from one document: route, charges, printed total, validation issues,
        and its reconciliation with a quote if one has been run."""
        with _tool_errors():
            return views.document_view(client.get_document(document_id))

    @mcp.tool(
        title="Reconcile invoice",
        annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False
        ),
    )
    def reconcile_invoice(document_id: DocumentId) -> views.ReconcileResult:
        """Compare a processed invoice with its quote and list every discrepancy (overcharge,
        unquoted charge, expired quote, ...). Only invoices can be reconciled.
        Safe to run again: it replaces the last result."""
        with _tool_errors():
            outcome = str(client.reconcile(document_id)["status"])
            document = None
            if outcome == "reconciled":  # only then is there a stored comparison to show
                document = views.document_view(client.get_document(document_id))
            return views.reconcile_result(outcome, document)

    @mcp.resource(
        "freightlens://documents/{document_id}",
        name="document",
        title="FreightLens document",
        description="One document as FreightLens read it, to attach to a conversation.",
        mime_type="application/json",
    )
    def document_resource(document_id: str) -> str:
        try:
            return views.document_view(client.get_document(document_id)).model_dump_json(indent=2)
        except FreightLensError as exc:
            raise ResourceError(str(exc)) from exc

    @mcp.prompt(title="Explain invoice discrepancies")
    def explain_discrepancies(document_id: str) -> str:
        """Explain an invoice's differences from its quote in plain English, for the person who pays it."""
        return (
            f"Run reconcile_invoice on document {document_id}. Then explain each discrepancy in plain "
            "English for an accounts-payable clerk: what was quoted, what was invoiced, and the difference. "
            "Quote amounts exactly as given in their 'display' fields; do not calculate anything yourself. "
            "If the outcome is not 'reconciled', explain its meaning instead. "
            "End with the questions to ask the carrier."
        )

    return mcp


@contextmanager
def _tool_errors() -> Iterator[None]:
    """Turn our known failures into tool errors, so the model reads the message and can recover.

    Any other exception counts as a crash: the SDK shows the model only "Error executing tool ..." and logs
    the details to stderr, so nothing internal leaks into the conversation.
    """
    try:
        yield
    except FreightLensError as exc:
        raise ToolError(str(exc)) from exc


def create_http_app(mcp: MCPServer, extra_hosts: Sequence[str] = ()) -> Starlette:
    """The server as a web app: MCP at /mcp (stateless) and a health check at /healthz.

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


def main(argv: Sequence[str] | None = None) -> None:
    """Entry point for the `freightlens-mcp` command.

    stdio (default): for hosts that start the server themselves, such as Claude Desktop.
    --transport http: runs as a web service at http://HOST:PORT/mcp. Settings can also come from the
    environment or .env: MCP_TRANSPORT, MCP_HOST, MCP_PORT and MCP_ALLOWED_HOSTS (comma-separated).
    """
    args = _parse_args(argv)
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one INFO line per request is noise in a host log
    try:
        settings = Settings.from_env()  # also loads .env, so the MCP_* values below can live there too
    except FreightLensError as exc:
        sys.exit(f"freightlens-mcp: {exc}")  # goes to stderr, which the host writes to its log

    transport = args.transport or os.getenv("MCP_TRANSPORT", "stdio")
    with FreightLensClient(settings) as client:
        server = create_server(client)
        if transport == "stdio":
            server.run()
            return
        host = args.host or os.getenv("MCP_HOST", "127.0.0.1")
        port = args.port or int(os.getenv("MCP_PORT", "8765"))
        extra_hosts = [h.strip() for h in os.getenv("MCP_ALLOWED_HOSTS", "").split(",") if h.strip()]
        uvicorn.run(create_http_app(server, extra_hosts), host=host, port=port)


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="freightlens-mcp", description="MCP server for FreightLens.")
    parser.add_argument("--transport", choices=["stdio", "http"], help="default: stdio, or MCP_TRANSPORT")
    parser.add_argument("--host", help="HTTP only. Address to listen on (default 127.0.0.1, or MCP_HOST)")
    parser.add_argument("--port", type=int, help="HTTP only. Port to listen on (default 8765, or MCP_PORT)")
    return parser.parse_args(argv)


if __name__ == "__main__":
    main()
