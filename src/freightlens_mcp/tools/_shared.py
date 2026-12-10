"""Parameter types and behaviour hints shared by the tool modules."""

from typing import Annotated

from mcp.types import ToolAnnotations
from pydantic import Field

DocumentId = Annotated[str, Field(description="The document's id (a UUID), as returned by list_documents.")]

READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)
"""Changes nothing, and talks only to FreightLens."""

WRITES_IDEMPOTENT = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False
)
"""Changes something in FreightLens, but running it again has no extra effect."""
