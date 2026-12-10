"""Assembles the FreightLens MCP server from its parts.

Every tool calls the FreightLens API through `FreightLensClient` and returns a view from `views.py`, so the
model only reads results that FreightLens's code computed. Reviewing a document (approve, correct, reject)
is deliberately not offered: that is a human decision with an audit trail.

Where things live: `tools/` (one module per topic), `resources.py` and `prompts.py` define what the server
offers; `context.py` hands them their dependencies; `http_app.py` and `cli.py` decide how it is reached
and started.
"""

from mcp.server import MCPServer

from freightlens_mcp import prompts, resources
from freightlens_mcp.client import FreightLensClient
from freightlens_mcp.context import AppContext, app_lifespan
from freightlens_mcp.tools import register_tools

INSTRUCTIONS = """\
FreightLens checks freight invoices against carrier quotes.
- Every amount is computed by FreightLens code. Quote the 'display' strings;
  never add, convert or recompute money.
- Typical flow: list_documents, then get_document, then reconcile_invoice for an invoice.
- Approving, correcting or rejecting a document under review is a human decision and is not available here.
"""


def create_server(client: FreightLensClient) -> MCPServer[AppContext]:
    """Build the server around a client. Tests pass a client that talks to a fake API."""
    mcp = MCPServer(name="freightlens", instructions=INSTRUCTIONS, lifespan=app_lifespan(client))
    register_tools(mcp)
    resources.register(mcp)
    prompts.register(mcp)
    return mcp
