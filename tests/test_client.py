"""Tests for the FreightLens client, against a fake API (no server, no Docker, no network)."""

import httpx
import pytest

from freightlens_mcp.client import FreightLensClient, FreightLensError, Settings

SETTINGS = Settings(api_url="http://freightlens.test", email="ops@example.com", password="s3cret")
DOC_ID = "afa3e997-974a-4998-adfa-d41ec9c53bf7"


class FakeAPI:
    """Pretends to be FreightLens. Each test lists what each endpoint answers, in order."""

    def __init__(self, routes: dict[tuple[str, str], list[httpx.Response]]) -> None:
        self.routes = {key: list(answers) for key, answers in routes.items()}
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.routes[(request.method, request.url.path)].pop(0)

    def paths(self) -> list[str]:
        return [request.url.path for request in self.requests]


def token(value: str) -> httpx.Response:
    return httpx.Response(200, json={"access_token": value, "token_type": "bearer"})


def client_for(api: FakeAPI) -> FreightLensClient:
    return FreightLensClient(SETTINGS, transport=httpx.MockTransport(api))


def test_logs_in_once_and_sends_the_token() -> None:
    api = FakeAPI(
        {
            ("POST", "/auth/login"): [token("t1")],
            ("GET", "/documents"): [httpx.Response(200, json=[]), httpx.Response(200, json=[])],
        }
    )
    with client_for(api) as client:
        client.list_documents()
        client.list_documents()

    assert api.paths() == ["/auth/login", "/documents", "/documents"]
    assert api.requests[1].headers["Authorization"] == "Bearer t1"


def test_expired_token_logs_in_again_and_retries_once() -> None:
    api = FakeAPI(
        {
            ("POST", "/auth/login"): [token("old"), token("new")],
            ("GET", "/documents"): [httpx.Response(401), httpx.Response(200, json=[{"id": DOC_ID}])],
        }
    )
    with client_for(api) as client:
        assert client.list_documents() == [{"id": DOC_ID}]

    assert api.paths() == ["/auth/login", "/documents", "/auth/login", "/documents"]
    assert api.requests[-1].headers["Authorization"] == "Bearer new"


def test_wrong_password_gives_a_clear_message() -> None:
    api = FakeAPI({("POST", "/auth/login"): [httpx.Response(401)]})
    with client_for(api) as client, pytest.raises(FreightLensError, match="rejected the email or password"):
        client.list_documents()


def test_unknown_document_points_to_list_documents() -> None:
    api = FakeAPI(
        {
            ("POST", "/auth/login"): [token("t1")],
            ("GET", f"/documents/{DOC_ID}"): [httpx.Response(404, json={"detail": "Document not found"})],
        }
    )
    with client_for(api) as client, pytest.raises(FreightLensError, match="list_documents"):
        client.get_document(DOC_ID)


def test_refused_reconcile_passes_on_the_api_reason() -> None:
    api = FakeAPI(
        {
            ("POST", "/auth/login"): [token("t1")],
            ("POST", f"/documents/{DOC_ID}/reconcile"): [
                httpx.Response(409, json={"detail": "Only an invoice can be reconciled"})
            ],
        }
    )
    with client_for(api) as client, pytest.raises(FreightLensError, match="Only an invoice"):
        client.reconcile(DOC_ID)


def test_server_error_gives_a_short_safe_message() -> None:
    api = FakeAPI(
        {
            ("POST", "/auth/login"): [token("t1")],
            ("GET", "/documents"): [httpx.Response(500, text="Traceback: secret internals")],
        }
    )
    with client_for(api) as client, pytest.raises(FreightLensError) as error:
        client.list_documents()

    assert str(error.value) == "FreightLens returned an unexpected error (500)."


@pytest.mark.parametrize("bad_id", ["../users", "123", "", f"{DOC_ID}/reconcile"])
def test_bad_document_id_is_rejected_before_any_request(bad_id: str) -> None:
    api = FakeAPI({})
    with client_for(api) as client, pytest.raises(FreightLensError, match="not a valid document id"):
        client.get_document(bad_id)

    assert api.requests == []


@pytest.mark.parametrize("limit", [0, 101])
def test_limit_outside_the_api_range_is_rejected(limit: int) -> None:
    with client_for(FakeAPI({})) as client, pytest.raises(FreightLensError, match="between 1 and 100"):
        client.list_documents(limit=limit)


def test_server_down_says_so() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Connection refused", request=request)

    client = FreightLensClient(SETTINGS, transport=httpx.MockTransport(refuse))
    with client, pytest.raises(FreightLensError, match="Is it running"):
        client.list_documents()


def test_missing_settings_are_named(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("freightlens_mcp.client.load_dotenv", lambda: None)  # ignore the real .env
    monkeypatch.setenv("FREIGHTLENS_API_URL", "http://freightlens.test")
    monkeypatch.delenv("FREIGHTLENS_EMAIL", raising=False)
    monkeypatch.delenv("FREIGHTLENS_PASSWORD", raising=False)

    with pytest.raises(FreightLensError, match="FREIGHTLENS_EMAIL, FREIGHTLENS_PASSWORD"):
        Settings.from_env()


def test_password_never_appears_in_settings_repr() -> None:
    assert "s3cret" not in repr(SETTINGS)
