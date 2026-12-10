"""Tools for finding and reading documents. Both are read-only."""

from __future__ import annotations

from typing import Annotated

from mcp.server import MCPServer
from pydantic import Field

from freightlens_mcp import views
from freightlens_mcp.context import AppContext, AppCtx, get_client
from freightlens_mcp.errors import tool_errors
from freightlens_mcp.tools._shared import READ_ONLY, DocumentId

Limit = Annotated[int, Field(ge=1, le=100, description="How many of the newest documents to return.")]


def list_documents(ctx: AppCtx, limit: Limit = 20) -> views.DocumentList:
    """List the newest quotes and invoices with their type and status. Start here to find document ids."""
    with tool_errors():
        return views.document_list(get_client(ctx).list_documents(limit))


def get_document(ctx: AppCtx, document_id: DocumentId) -> views.DocumentView:
    """Show what FreightLens read from one document: route, charges, printed total, validation issues,
    and its reconciliation with a quote if one has been run."""
    with tool_errors():
        return views.document_view(get_client(ctx).get_document(document_id))


def register(mcp: MCPServer[AppContext]) -> None:
    mcp.add_tool(list_documents, title="List documents", annotations=READ_ONLY)
    mcp.add_tool(get_document, title="Get document", annotations=READ_ONLY)
