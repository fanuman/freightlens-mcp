"""Checks the access tokens that clients send to the HTTP server (an OAuth "resource server").

Keycloak signs every token with its private key and publishes the matching public keys (the JWKS). This
module downloads those public keys, checks the signature, and then checks who issued the token (`iss`),
that it has not expired (`exp`) and that it was made for this server (`aud`). The MCP SDK calls
`verify_token` on every request and itself answers 401 (no valid token) or 403 (scope missing).

stdio needs none of this: there the host starts the server on the user's own machine.
"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass
from typing import Any

import anyio
import httpx
import jwt
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings

logger = logging.getLogger(__name__)

ALGORITHMS = ["RS256"]  # Keycloak's default. Pinned, so a token can't pick a weaker algorithm, or "none".
REQUIRED_CLAIMS = ["iss", "aud", "exp", "iat", "sub"]  # a token missing any of these is refused
LEEWAY_SECONDS = 30  # allowed clock difference between Keycloak and this server
MIN_REFRESH_SECONDS = 30  # download the keys at most this often, however many unknown keys tokens name


class AuthConfigError(Exception):
    """The auth settings are missing or invalid, so the HTTP server must not start."""


@dataclass(frozen=True)
class AuthConfig:
    """Who issues tokens, and what this server is called in them. Read from the environment or .env."""

    issuer: str  # must equal the token's `iss` exactly, e.g. http://localhost:8080/realms/freightlens
    resource_url: str  # this server's public URL, e.g. http://localhost:8765/mcp; must be in the `aud`
    jwks_url: str  # where to download the public keys; a network address, so it may differ from `issuer`
    required_scope: str = "freightlens:read"

    @classmethod
    def from_env(cls) -> AuthConfig:
        issuer = os.getenv("KEYCLOAK_ISSUER", "").strip().rstrip("/")
        resource_url = os.getenv("MCP_RESOURCE_URL", "").strip().rstrip("/")
        required = {"KEYCLOAK_ISSUER": issuer, "MCP_RESOURCE_URL": resource_url}
        missing = [name for name, value in required.items() if not value]
        if missing:
            raise AuthConfigError(f"Missing settings: {', '.join(missing)}. See .env.example.")
        # Inside Docker, Keycloak is reached at another address than the one in `iss`, hence the override.
        jwks_url = os.getenv("KEYCLOAK_JWKS_URL", "").strip() or f"{issuer}/protocol/openid-connect/certs"
        return cls(issuer=issuer, resource_url=resource_url, jwks_url=jwks_url)

    def sdk_settings(self) -> AuthSettings:
        """The SDK's view: it answers 401/403 and serves /.well-known/oauth-protected-resource/mcp."""
        return AuthSettings(
            issuer_url=self.issuer,  # type: ignore[arg-type]  # pydantic turns the string into a URL
            resource_server_url=self.resource_url,  # type: ignore[arg-type]
            required_scopes=[self.required_scope],
            validate_token_resource=False,  # `verify_token` checks the audience itself
        )


class KeycloakTokenVerifier:
    """The SDK's `TokenVerifier`: turns a bearer token into an `AccessToken`, or None if it is not trusted."""

    def __init__(self, config: AuthConfig, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        # `transport` exists for tests: they pass a fake Keycloak, so no real one is needed.
        self._config = config
        self._transport = transport
        self._keys: dict[str, jwt.PyJWK] = {}  # key id (`kid`) -> public key
        self._fetched_at = float("-inf")
        self._lock = anyio.Lock()

    async def verify_token(self, token: str) -> AccessToken | None:
        try:
            claims = await self._decode(token)
        except (jwt.PyJWTError, httpx.HTTPError) as exc:
            logger.info("Refused a token: %s", exc)  # the reason only; tokens are never logged
            return None
        scope = claims.get("scope")
        return AccessToken(
            token=token,
            client_id=str(claims.get("azp", "")),  # the app that asked for the token
            scopes=scope.split() if isinstance(scope, str) else [],
            expires_at=int(claims["exp"]),
            resource=self._config.resource_url,  # checked in `_decode`
            subject=str(claims["sub"]),  # the user
            claims=claims,
        )

    async def _decode(self, token: str) -> dict[str, Any]:
        """Check the signature first, then iss, aud and exp. Raises if anything is wrong."""
        key = await self._key(jwt.get_unverified_header(token).get("kid"))
        claims: dict[str, Any] = jwt.decode(
            token,
            key,
            algorithms=ALGORITHMS,
            issuer=self._config.issuer,
            audience=self._config.resource_url,  # Keycloak's `aud` is a list: this URL must be in it
            leeway=LEEWAY_SECONDS,
            options={"require": REQUIRED_CLAIMS},
        )
        return claims

    async def _key(self, kid: object) -> jwt.PyJWK:
        """The public key the token names. An unknown key id may mean Keycloak has a new key."""
        if not isinstance(kid, str):
            raise jwt.InvalidTokenError("the token names no signing key (kid)")
        if kid not in self._keys:
            await self._refresh_keys()
        try:
            return self._keys[kid]
        except KeyError:
            raise jwt.InvalidTokenError(f"unknown signing key {kid!r}") from None

    async def _refresh_keys(self) -> None:
        """Download the public keys, at most once every MIN_REFRESH_SECONDS.

        The limit stops tokens with made-up key ids from making this server flood Keycloak. The time is
        recorded before the download, so a Keycloak that is down is also asked only that often.
        """
        async with self._lock:
            if time.monotonic() - self._fetched_at < MIN_REFRESH_SECONDS:
                return
            self._fetched_at = time.monotonic()
            async with httpx.AsyncClient(transport=self._transport, timeout=10.0) as http:
                response = await http.get(self._config.jwks_url)
                response.raise_for_status()
            self._keys = _signing_keys(response.json())
            logger.info("Loaded %d signing key(s) from %s", len(self._keys), self._config.jwks_url)


def _signing_keys(jwks: Any) -> dict[str, jwt.PyJWK]:
    """Keep the RS256 signing keys. Keycloak also publishes an encryption key (`use: enc`); it is skipped."""
    keys: dict[str, jwt.PyJWK] = {}
    entries = jwks.get("keys") if isinstance(jwks, dict) else None
    for data in entries if isinstance(entries, list) else []:
        if not isinstance(data, dict) or not isinstance(data.get("kid"), str):
            continue
        if data.get("use", "sig") != "sig" or data.get("alg", "RS256") not in ALGORITHMS:
            continue
        try:
            keys[data["kid"]] = jwt.PyJWK(data)
        except jwt.PyJWKError:
            continue
    return keys
