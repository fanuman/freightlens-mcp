"""Turn FreightLens failures into MCP errors that the model, or the app, can read.

Known failures (`FreightLensError`) keep their message, so the model can recover ("Call list_documents to
see valid ids."). Any other exception is treated by the SDK as a crash: the model sees only a generic
message and the details go to the server log (stderr), so nothing internal leaks into the conversation.
"""

from collections.abc import Iterator
from contextlib import contextmanager

from mcp.server.mcpserver.exceptions import ResourceError, ToolError

from freightlens_mcp.client import FreightLensError


@contextmanager
def tool_errors() -> Iterator[None]:
    """Wrap a tool's work: a FreightLensError becomes a tool error result (`is_error: true`)."""
    try:
        yield
    except FreightLensError as exc:
        raise ToolError(str(exc)) from exc


@contextmanager
def resource_errors() -> Iterator[None]:
    """Wrap a resource read: a FreightLensError becomes a protocol error that carries our message."""
    try:
        yield
    except FreightLensError as exc:
        raise ResourceError(str(exc)) from exc
