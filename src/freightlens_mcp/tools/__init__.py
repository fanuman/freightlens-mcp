"""All tools, grouped by topic: one module per topic, each with a `register()` that lists its tools.

To add a tool, write it in the right module and add one line to that module's `register()`. To add a topic,
create a module with a `register()` and call it below.
"""

from mcp.server import MCPServer

from freightlens_mcp.context import AppContext
from freightlens_mcp.tools import documents, reconciliation


def register_tools(mcp: MCPServer[AppContext]) -> None:
    documents.register(mcp)
    reconciliation.register(mcp)
