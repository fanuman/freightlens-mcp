"""Tests for token checks: the verifier on its own, then the whole HTTP server with auth switched on.

Keycloak is faked: each test run makes its own RSA key pair, signs tokens with the private key and serves
the public key as a JWKS through `httpx.MockTransport`, the way Keycloak serves its /certs page.
"""

import socket
import threading
import time
from collections.abc import Iterator
from typing import Any

import httpx
import jwt
import pytest
import uvicorn
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

from freightlens_mcp.auth import AuthConfig, AuthConfigError, KeycloakTokenVerifier
from freightlens_mcp.cli import main
from freightlens_mcp.client import FreightLensClient, Settings
from freightlens_mcp.http_app import create_http_app
from freightlens_mcp.server import create_server

ISSUER = "http://keycloak.test/realms/freightlens"
RESOURCE = "http://localhost:8765/mcp"
CONFIG = AuthConfig(issuer=ISSUER, resource_url=RESOURCE, jwks_url=f"{ISSUER}/protocol/openid-connect/certs")
KID = "signing-key-1"

PRIVATE_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)  # not Keycloak's: forged tokens
SIGNING_JWK = RSAAlgorithm.to_jwk(PRIVATE_KEY.public_key(), as_dict=True) | {
    "kid": KID,
    "use": "sig",
    "alg": "RS256",
}
ENCRYPTION_JWK = SIGNING_JWK | {"kid": "encryption-key", "use": "enc", "alg": "RSA-OAEP"}  # must be skipped


class FakeKeycloak:
    """Serves the JWKS and counts how often it was downloaded."""

    def __init__(self) -> None:
        self.downloads = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert str(request.url) == CONFIG.jwks_url
        self.downloads += 1
        return httpx.Response(200, json={"keys": [ENCRYPTION_JWK, SIGNING_JWK]})


def make_token(*, key: Any = PRIVATE_KEY, kid: str = KID, algorithm: str = "RS256", **changes: Any) -> str:
    """Omar's Token 1 as Keycloak would sign it. Keyword arguments change claims; None removes one."""
    now = int(time.time())
    claims: dict[str, Any] = {
        "iss": ISSUER,
        "aud": [RESOURCE, "freightlens-mcp", "account"],
        "exp": now + 300,
        "iat": now,
        "sub": "5c4a4f7d-731c-4f2d-a367-d650ba2ed0b6",
        "azp": "freightlens-dev-cli",
        "scope": "openid freightlens:read profile email",
        "email": "omar@globex.example.com",
    }
    claims.update(changes)
    claims = {name: value for name, value in claims.items() if value is not None}
    return jwt.encode(claims, key, algorithm=algorithm, headers={"kid": kid})


@pytest.fixture
def keycloak() -> FakeKeycloak:
    return FakeKeycloak()


@pytest.fixture
def verifier(keycloak: FakeKeycloak) -> KeycloakTokenVerifier:
    return KeycloakTokenVerifier(CONFIG, transport=httpx.MockTransport(keycloak))


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


# The verifier on its own.


@pytest.mark.anyio
async def test_a_valid_token_is_accepted(verifier: KeycloakTokenVerifier) -> None:
    access = await verifier.verify_token(make_token())

    assert access is not None
    assert access.subject == "5c4a4f7d-731c-4f2d-a367-d650ba2ed0b6"
    assert access.client_id == "freightlens-dev-cli"
    assert "freightlens:read" in access.scopes
    assert access.resource == RESOURCE
    assert access.claims is not None and access.claims["email"] == "omar@globex.example.com"


@pytest.mark.anyio
@pytest.mark.parametrize(
    "token",
    [
        pytest.param(make_token(aud="freightlens-api"), id="made for another service"),
        pytest.param(make_token(iss="http://evil.test/realms/freightlens"), id="another issuer"),
        pytest.param(make_token(exp=int(time.time()) - 120), id="expired"),
        pytest.param(make_token(key=OTHER_KEY), id="forged signature"),
        pytest.param(make_token(kid="no-such-key"), id="unknown key id"),
        pytest.param(make_token(sub=None), id="no subject"),
        pytest.param(make_token(exp=None), id="no expiry"),
        pytest.param(jwt.encode({"iss": ISSUER, "aud": RESOURCE}, "", algorithm="none"), id="alg none"),
        pytest.param("not-a-jwt", id="not a token"),
    ],
)
async def test_untrusted_tokens_are_refused(verifier: KeycloakTokenVerifier, token: str) -> None:
    assert await verifier.verify_token(token) is None


@pytest.mark.anyio
async def test_hs256_tokens_are_refused(verifier: KeycloakTokenVerifier) -> None:
    # The classic trick: sign with HS256, using public key text as the shared secret, hoping the server
    # uses the same public key to check it. Only RS256 is allowed, so the algorithm alone is refused.
    public_text = SIGNING_JWK["n"]
    token = jwt.encode({"iss": ISSUER, "aud": RESOURCE}, public_text, algorithm="HS256", headers={"kid": KID})

    assert await verifier.verify_token(token) is None


@pytest.mark.anyio
async def test_keys_are_downloaded_once_and_unknown_keys_cannot_flood_keycloak(
    verifier: KeycloakTokenVerifier, keycloak: FakeKeycloak
) -> None:
    for _ in range(5):
        assert await verifier.verify_token(make_token()) is not None
    for _ in range(5):
        assert await verifier.verify_token(make_token(kid="made-up")) is None

    assert keycloak.downloads == 1


@pytest.mark.anyio
async def test_keycloak_being_down_refuses_the_token() -> None:
    down = KeycloakTokenVerifier(CONFIG, transport=httpx.MockTransport(lambda _: httpx.Response(503)))

    assert await down.verify_token(make_token()) is None


# Settings.


def test_settings_come_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KEYCLOAK_ISSUER", ISSUER + "/")
    monkeypatch.setenv("MCP_RESOURCE_URL", RESOURCE)
    monkeypatch.delenv("KEYCLOAK_JWKS_URL", raising=False)

    config = AuthConfig.from_env()

    assert config.issuer == ISSUER  # trailing slash removed: `iss` is compared exactly
    assert config.jwks_url == f"{ISSUER}/protocol/openid-connect/certs"


def test_the_key_address_can_differ_from_the_issuer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KEYCLOAK_ISSUER", ISSUER)
    monkeypatch.setenv("MCP_RESOURCE_URL", RESOURCE)
    monkeypatch.setenv("KEYCLOAK_JWKS_URL", "http://host.docker.internal:8080/certs")

    assert AuthConfig.from_env().jwks_url == "http://host.docker.internal:8080/certs"


def test_missing_settings_are_named(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KEYCLOAK_ISSUER", ISSUER)
    monkeypatch.delenv("MCP_RESOURCE_URL", raising=False)

    with pytest.raises(AuthConfigError, match="MCP_RESOURCE_URL"):
        AuthConfig.from_env()


def test_http_refuses_to_start_without_auth_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("freightlens_mcp.client.load_dotenv", lambda: None)  # ignore the real .env
    monkeypatch.setenv("FREIGHTLENS_API_URL", "http://freightlens.test")
    monkeypatch.setenv("FREIGHTLENS_EMAIL", "ops@example.com")
    monkeypatch.setenv("FREIGHTLENS_PASSWORD", "s3cret")
    for name in ("KEYCLOAK_ISSUER", "MCP_RESOURCE_URL", "MCP_AUTH"):
        monkeypatch.delenv(name, raising=False)

    with pytest.raises(SystemExit, match="KEYCLOAK_ISSUER"):
        main(["--transport", "http"])


# The whole HTTP server with auth on.


def fake_freightlens(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/auth/login":
        return httpx.Response(200, json={"access_token": "t1"})
    return httpx.Response(200, json=[])


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    port = _free_port()
    config = AuthConfig(issuer=ISSUER, resource_url=f"http://127.0.0.1:{port}/mcp", jwks_url=CONFIG.jwks_url)
    verifier = KeycloakTokenVerifier(config, transport=httpx.MockTransport(FakeKeycloak()))
    settings = Settings(api_url="http://freightlens.test", email="ops@example.com", password="s3cret")
    with FreightLensClient(settings, transport=httpx.MockTransport(fake_freightlens)) as freightlens:
        app = create_http_app(create_server(freightlens, config, token_verifier=verifier))
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        deadline = time.monotonic() + 10
        while not server.started:
            if time.monotonic() > deadline:
                raise RuntimeError("the test server did not start")
            time.sleep(0.05)
        yield f"http://127.0.0.1:{port}"
        server.should_exit = True
        thread.join(timeout=10)


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-11-25",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "1.0"},
    },
}


def post_mcp(base_url: str, token: str | None) -> httpx.Response:
    headers = {"Accept": "application/json, text/event-stream"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    return httpx.post(f"{base_url}/mcp", json=INITIALIZE, headers=headers, timeout=10)


def test_no_token_gets_401_and_where_to_log_in(base_url: str) -> None:
    response = post_mcp(base_url, None)

    assert response.status_code == 401
    expected = f'resource_metadata="{base_url}/.well-known/oauth-protected-resource/mcp"'
    assert expected in response.headers["www-authenticate"]


def test_a_bad_token_gets_401(base_url: str) -> None:
    assert post_mcp(base_url, make_token(key=OTHER_KEY)).status_code == 401


def test_a_token_for_another_service_gets_401(base_url: str) -> None:
    assert post_mcp(base_url, make_token(aud="freightlens-api")).status_code == 401


def test_a_token_without_the_scope_gets_403(base_url: str) -> None:
    response = post_mcp(base_url, make_token(aud=f"{base_url}/mcp", scope="openid profile"))

    assert response.status_code == 403
    assert response.json()["error"] == "insufficient_scope"


def test_a_valid_token_reaches_the_mcp_server(base_url: str) -> None:
    response = post_mcp(base_url, make_token(aud=[f"{base_url}/mcp", "freightlens-mcp"]))

    assert response.status_code == 200


def test_the_server_says_where_to_log_in(base_url: str) -> None:
    response = httpx.get(f"{base_url}/.well-known/oauth-protected-resource/mcp")

    assert response.status_code == 200
    assert response.json()["resource"] == f"{base_url}/mcp"
    assert response.json()["authorization_servers"] == [ISSUER]
    assert response.json()["scopes_supported"] == ["freightlens:read"]


def test_the_health_check_needs_no_token(base_url: str) -> None:
    assert httpx.get(f"{base_url}/healthz").status_code == 200
