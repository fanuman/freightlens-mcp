"""Resources: data a user or app attaches to a conversation. The model never fetches these itself."""

from __future__ import annotations

from mcp.server import MCPServer

from freightlens_mcp import views
from freightlens_mcp.context import AppContext, AppCtx, get_client
from freightlens_mcp.errors import resource_errors

DOCUMENT_URI = "freightlens://documents/{document_id}"


def read_document(ctx: AppCtx, document_id: str) -> str:
    """One document as FreightLens read it, as JSON."""
    with resource_errors():
        return views.document_view(get_client(ctx).get_document(document_id)).model_dump_json(indent=2)


def register(mcp: MCPServer[AppContext]) -> None:
    mcp.resource(
        DOCUMENT_URI,
        name="document",
        title="FreightLens document",
        description="One document as FreightLens read it, to attach to a conversation.",
        mime_type="application/json",
    )(read_document)
