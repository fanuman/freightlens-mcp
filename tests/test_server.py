"""Tests for the MCP server, through a real MCP client connected in-process.

Each test talks MCP to the server exactly as a host would (tools/list, tools/call, resources/read,
prompts/get). Behind the server, FreightLens is faked, so no API, database or network is needed.
"""

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest
from mcp import Client
from mcp.shared.exceptions import MCPError

from freightlens_mcp.cli import main
from freightlens_mcp.client import FreightLensClient, Settings
from freightlens_mcp.server import create_server

pytestmark = pytest.mark.anyio

SETTINGS = Settings(api_url="http://freightlens.test", email="ops@example.com", password="s3cret")
DOC_ID = "afa3e997-974a-4998-adfa-d41ec9c53bf7"
QUOTE_ID = "ebe86c25-27cb-484c-9ca1-7c32e4d5fe3f"

SUMMARY = {
    "id": DOC_ID,
    "filename": "invoice.pdf",
    "doc_type": "invoice",
    "status": "processed",
    "created_at": "2026-10-23T13:56:06Z",
}
INVOICE = {
    **SUMMARY,
    "extraction": {
        "id": "0b1d2c3e-0000-4000-8000-000000000001",
        "status": "ok",
        "doc_type": "invoice",
        "reference": "INV-791511",
        "quote_reference": "Q-2026-1001",
        "doc_date": "2026-10-20",
        "valid_until": None,
        "currency": "USD",
        "origin": "PKKHI",
        "destination": "CNSHA",
        "equipment": "40HC",
        "total_minor": 28600,
        "issues": [],
        "charges": [
            {
                "position": 0,
                "code": "THC_ORIGIN",
                "label": "Origin Terminal Handling",
                "amount_minor": 28600,
                "known": True,
            },
        ],
    },
    "reconciliation": {
        "id": "0b1d2c3e-0000-4000-8000-000000000002",
        "quote_document_id": QUOTE_ID,
        "match_method": "reference",
        "currency": "USD",
        "total_variance_minor": 5600,
        "status": "has_discrepancies",
        "discrepancies": [
            {
                "position": 0,
                "type": "OVERCHARGE",
                "charge_code": "THC_ORIGIN",
                "label": "Origin Terminal Handling",
                "quoted_minor": 23000,
                "invoiced_minor": 28600,
                "variance_minor": 5600,
                "note": "",
                "explanation": None,
            },
        ],
    },
    "reviews": [],
    "pending_review": None,
}


class FakeAPI:
    """Pretends to be FreightLens: a fixed answer per endpoint, and a record of every request."""

    def __init__(self, routes: dict[tuple[str, str], tuple[int, Any]]) -> None:
        self.routes = {("POST", "/auth/login"): (200, {"access_token": "t1"}), **routes}
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        status, body = self.routes[(request.method, request.url.path)]
        return httpx.Response(status, json=body)

    def calls(self) -> list[str]:
        """The API calls made, apart from logging in."""
        return [f"{r.method} {r.url.path}" for r in self.requests if r.url.path != "/auth/login"]


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@asynccontextmanager
async def connected(api: FakeAPI) -> AsyncIterator[Client]:
    """An MCP client connected in-process to our server, whose FreightLens is the fake API."""
    with FreightLensClient(SETTINGS, transport=httpx.MockTransport(api)) as freightlens:
        async with Client(create_server(freightlens)) as client:
            yield client


def text_of(result: Any) -> str:
    return str(result.content[0].text)


async def test_tools_are_listed_with_their_hints_and_limits() -> None:
    async with connected(FakeAPI({})) as client:
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}

    assert set(tools) == {"list_documents", "get_document", "reconcile_invoice"}
    assert tools["list_documents"].annotations.read_only_hint is True
    assert tools["get_document"].annotations.read_only_hint is True
    reconcile = tools["reconcile_invoice"].annotations
    assert reconcile.read_only_hint is False
    assert reconcile.destructive_hint is False
    assert reconcile.idempotent_hint is True
    limit = tools["list_documents"].input_schema["properties"]["limit"]
    assert (limit["minimum"], limit["maximum"]) == (1, 100)
    assert all(tool.output_schema for tool in tools.values())


async def test_list_documents_returns_summaries() -> None:
    api = FakeAPI({("GET", "/documents"): (200, [SUMMARY])})
    async with connected(api) as client:
        result = await client.call_tool("list_documents", {"limit": 5})

    assert result.is_error is False
    assert result.structured_content["count"] == 1
    assert result.structured_content["documents"][0]["doc_type"] == "invoice"
    assert api.requests[-1].url.params["limit"] == "5"


async def test_get_document_gives_money_already_formatted_by_code() -> None:
    api = FakeAPI({("GET", f"/documents/{DOC_ID}"): (200, INVOICE)})
    async with connected(api) as client:
        document = (await client.call_tool("get_document", {"document_id": DOC_ID})).structured_content

    assert document["printed_total"]["display"] == "USD 286.00"
    assert document["route"] == "PKKHI -> CNSHA"
    assert document["reconciliation"]["match_method"] == "reference"
    assert document["reconciliation"]["discrepancies"][0]["variance"]["display"] == "USD 56.00"


async def test_reconcile_invoice_returns_outcome_meaning_and_discrepancies() -> None:
    api = FakeAPI(
        {
            ("POST", f"/documents/{DOC_ID}/reconcile"): (
                200,
                {"status": "reconciled", "discrepancy_count": 1},
            ),
            ("GET", f"/documents/{DOC_ID}"): (200, INVOICE),
        }
    )
    async with connected(api) as client:
        result = (await client.call_tool("reconcile_invoice", {"document_id": DOC_ID})).structured_content

    assert result["outcome"] == "reconciled"
    assert result["meaning"].startswith("The invoice was compared with its quote")
    assert result["reconciliation"]["discrepancies"][0]["type"] == "OVERCHARGE"


async def test_unmatched_invoice_gets_its_meaning_and_no_extra_read() -> None:
    api = FakeAPI({("POST", f"/documents/{DOC_ID}/reconcile"): (200, {"status": "ambiguous"})})
    async with connected(api) as client:
        result = (await client.call_tool("reconcile_invoice", {"document_id": DOC_ID})).structured_content

    assert result["outcome"] == "ambiguous"
    assert "A person must choose" in result["meaning"]
    assert result["reconciliation"] is None
    assert api.calls() == [f"POST /documents/{DOC_ID}/reconcile"]


async def test_bad_id_is_a_tool_error_the_model_can_read() -> None:
    api = FakeAPI({})
    async with connected(api) as client:
        result = await client.call_tool("get_document", {"document_id": "abc"})

    assert result.is_error is True
    assert "not a valid document id" in text_of(result)
    assert api.requests == []


async def test_api_refusal_reaches_the_model() -> None:
    reason = "only an invoice that has been read can be reconciled"
    api = FakeAPI({("POST", f"/documents/{QUOTE_ID}/reconcile"): (409, {"detail": reason})})
    async with connected(api) as client:
        result = await client.call_tool("reconcile_invoice", {"document_id": QUOTE_ID})

    assert result.is_error is True
    assert reason in text_of(result)


async def test_limit_outside_the_schema_is_rejected_before_any_api_call() -> None:
    api = FakeAPI({})
    async with connected(api) as client:
        result = await client.call_tool("list_documents", {"limit": 0})

    assert result.is_error is True
    assert api.requests == []


async def test_a_crash_does_not_leak_details_to_the_model() -> None:
    api = FakeAPI({("GET", f"/documents/{DOC_ID}"): (200, {"unexpected": "shape"})})
    async with connected(api) as client:
        result = await client.call_tool("get_document", {"document_id": DOC_ID})

    assert result.is_error is True
    assert "KeyError" not in text_of(result)
    assert "unexpected" not in text_of(result)


async def test_document_resource_returns_the_same_view_as_json() -> None:
    api = FakeAPI({("GET", f"/documents/{DOC_ID}"): (200, INVOICE)})
    async with connected(api) as client:
        result = await client.read_resource(f"freightlens://documents/{DOC_ID}")

    document = json.loads(result.contents[0].text)
    assert document["printed_total"]["display"] == "USD 286.00"


async def test_document_resource_explains_a_bad_id() -> None:
    async with connected(FakeAPI({})) as client:
        with pytest.raises(MCPError) as error:
            await client.read_resource("freightlens://documents/abc")

    assert "not a valid document id" in error.value.message


async def test_prompt_names_the_document_and_forbids_arithmetic() -> None:
    async with connected(FakeAPI({})) as client:
        prompt = await client.get_prompt("explain_discrepancies", {"document_id": DOC_ID})

    text = prompt.messages[0].content.text
    assert prompt.messages[0].role == "user"
    assert DOC_ID in text
    assert "do not calculate" in text


def test_main_stops_with_a_clear_message_when_settings_are_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("freightlens_mcp.client.load_dotenv", lambda: None)  # ignore the real .env
    for name in ("FREIGHTLENS_API_URL", "FREIGHTLENS_EMAIL", "FREIGHTLENS_PASSWORD"):
        monkeypatch.delenv(name, raising=False)

    with pytest.raises(SystemExit, match="Missing settings"):
        main([])
