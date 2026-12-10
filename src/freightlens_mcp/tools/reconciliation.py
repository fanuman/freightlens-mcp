"""Tools that compare an invoice with its quote."""

from __future__ import annotations

from mcp.server import MCPServer

from freightlens_mcp import views
from freightlens_mcp.context import AppContext, AppCtx, get_client
from freightlens_mcp.errors import tool_errors
from freightlens_mcp.tools._shared import WRITES_IDEMPOTENT, DocumentId


def reconcile_invoice(ctx: AppCtx, document_id: DocumentId) -> views.ReconcileResult:
    """Compare a processed invoice with its quote and list every discrepancy (overcharge,
    unquoted charge, expired quote, ...). Only invoices can be reconciled.
    Safe to run again: it replaces the last result."""
    client = get_client(ctx)
    with tool_errors():
        outcome = str(client.reconcile(document_id)["status"])
        document = None
        if outcome == "reconciled":  # only then is there a stored comparison to show
            document = views.document_view(client.get_document(document_id))
        return views.reconcile_result(outcome, document)


def register(mcp: MCPServer[AppContext]) -> None:
    mcp.add_tool(reconcile_invoice, title="Reconcile invoice", annotations=WRITES_IDEMPOTENT)
