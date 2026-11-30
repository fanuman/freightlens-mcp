"""The FreightLens MCP server: three tools, one resource template and one prompt.

Every tool calls the FreightLens API through `FreightLensClient` and returns a view from `views.py`, so the
model only reads results that FreightLens's code computed. Reviewing a document (approve, correct, reject)
is deliberately not offered: that is a human decision with an audit trail.
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ResourceError, ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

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


def main() -> None:
    """Entry point for the `freightlens-mcp` command. Speaks MCP over stdio."""
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one INFO line per request is noise in a host log
    try:
        settings = Settings.from_env()
    except FreightLensError as exc:
        sys.exit(f"freightlens-mcp: {exc}")  # goes to stderr, which the host writes to its log
    with FreightLensClient(settings) as client:
        create_server(client).run()


if __name__ == "__main__":
    main()
