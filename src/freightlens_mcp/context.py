"""Shared dependencies for tools, resources and prompts, delivered by the SDK through the request context.

The server's lifespan builds one `AppContext` when the server starts. A handler asks for it by adding a
`ctx: AppCtx` parameter: the SDK fills it in and leaves it out of the input schema, so the model never sees
it. Handlers call `get_client(ctx)` instead of reaching for a global, which keeps them easy to test, and
per-caller authentication later only has to change this module.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from functools import partial
from typing import Any

from mcp.server import MCPServer
from mcp.server.mcpserver import Context

from freightlens_mcp.client import FreightLensClient


@dataclass(frozen=True)
class AppContext:
    """Everything the handlers share while the server runs."""

    client: FreightLensClient


AppCtx = Context[AppContext, Any]
"""The type of the `ctx` parameter a handler declares to receive the `AppContext`."""

Lifespan = Callable[[MCPServer[AppContext]], AbstractAsyncContextManager[AppContext]]


def app_lifespan(client: FreightLensClient) -> Lifespan:
    """A lifespan that hands `client` to every handler. Whoever created the client also closes it."""
    return partial(_lifespan, client=client)


@asynccontextmanager
async def _lifespan(
    _server: MCPServer[AppContext], *, client: FreightLensClient
) -> AsyncIterator[AppContext]:
    yield AppContext(client=client)


def get_client(ctx: AppCtx) -> FreightLensClient:
    """The FreightLens client for this request."""
    return ctx.request_context.lifespan_context.client
