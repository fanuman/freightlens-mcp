"""HTTP client for the FreightLens API.

The MCP server reaches FreightLens only through this client, the same way the web app does, so login,
tenant isolation and validation all stay inside FreightLens. This package never touches the database.
"""

from __future__ import annotations

import logging
import os
import uuid
from dataclasses import dataclass, field
from types import TracebackType
from typing import Any, Self

import httpx
from dotenv import load_dotenv

logger = logging.getLogger(__name__)

JSONObject = dict[str, Any]
MAX_LIST_LIMIT = 100  # the API's own upper bound for GET /documents


class FreightLensError(Exception):
    """A failure that can be explained in plain words to the model and, through it, to the user."""


@dataclass(frozen=True)
class Settings:
    """Where FreightLens is and whose account to use. Read from the environment or a .env file."""

    api_url: str
    email: str
    password: str = field(repr=False)  # never printed in logs or tracebacks

    @classmethod
    def from_env(cls) -> Settings:
        load_dotenv()
        names = ("FREIGHTLENS_API_URL", "FREIGHTLENS_EMAIL", "FREIGHTLENS_PASSWORD")
        values = {name: os.getenv(name, "").strip() for name in names}
        missing = [name for name, value in values.items() if not value]
        if missing:
            raise FreightLensError(f"Missing settings: {', '.join(missing)}. See .env.example.")
        return cls(*values.values())


class FreightLensClient:
    """Logs in once, sends the token with every call, and logs in again when the token expires."""

    def __init__(
        self, settings: Settings, *, transport: httpx.BaseTransport | None = None, timeout: float = 30.0
    ) -> None:
        # `transport` exists for tests: they pass a fake one, so no real server is needed.
        self._settings = settings
        self._http = httpx.Client(base_url=settings.api_url.rstrip("/"), timeout=timeout, transport=transport)
        self._token: str | None = None

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        self.close()

    def close(self) -> None:
        self._http.close()

    # The three calls the MCP tools need.

    def list_documents(self, limit: int = 50) -> list[JSONObject]:
        if not 1 <= limit <= MAX_LIST_LIMIT:
            raise FreightLensError(f"limit must be between 1 and {MAX_LIST_LIMIT}.")
        return _as_list(self._request("GET", "/documents", params={"limit": limit}))

    def get_document(self, document_id: str) -> JSONObject:
        return _as_object(self._request("GET", f"/documents/{_checked_id(document_id)}"))

    def reconcile(self, document_id: str) -> JSONObject:
        return _as_object(self._request("POST", f"/documents/{_checked_id(document_id)}/reconcile"))

    # Plumbing.

    def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        if self._token is None:
            self._login()
        response = self._send(method, path, headers=self._auth_header(), **kwargs)
        if response.status_code == httpx.codes.UNAUTHORIZED:
            # Tokens last 60 minutes. Log in again and retry once (a wrong password stops at _login).
            logger.info("FreightLens token expired; logging in again")
            self._login()
            response = self._send(method, path, headers=self._auth_header(), **kwargs)
        _raise_for_error(response)
        return response.json()

    def _login(self) -> None:
        credentials = {"email": self._settings.email, "password": self._settings.password}
        response = self._send("POST", "/auth/login", json=credentials)
        if response.status_code == httpx.codes.UNAUTHORIZED:
            raise FreightLensError("FreightLens rejected the email or password in .env.")
        _raise_for_error(response)
        token = _as_object(response.json()).get("access_token")
        if not isinstance(token, str):
            raise FreightLensError("FreightLens login returned no token.")
        self._token = token

    def _send(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        try:
            return self._http.request(method, path, **kwargs)
        except httpx.TimeoutException as exc:
            raise FreightLensError("FreightLens did not answer in time. Try again shortly.") from exc
        except httpx.TransportError as exc:
            message = f"Can't reach FreightLens at {self._http.base_url}. Is it running?"
            raise FreightLensError(message) from exc

    def _auth_header(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._token}"}


def _raise_for_error(response: httpx.Response) -> None:
    """Turn the API's error answers into messages the model can act on."""
    if response.status_code == httpx.codes.NOT_FOUND:
        raise FreightLensError("Document not found. Call list_documents to see valid ids.")
    if response.status_code == httpx.codes.CONFLICT:  # e.g. "this document is not an invoice"
        raise FreightLensError(_detail(response) or "FreightLens refused this request.")
    if response.is_error:
        # Unexpected: keep the details in our log (stderr), give the model a short, safe message.
        logger.error(
            "FreightLens returned %s for %s %s",
            response.status_code,
            response.request.method,
            response.request.url.path,
        )
        raise FreightLensError(f"FreightLens returned an unexpected error ({response.status_code}).")


def _detail(response: httpx.Response) -> str | None:
    """FastAPI puts its error message in {"detail": "..."}; return it if it is there."""
    try:
        detail = response.json().get("detail")
    except (ValueError, AttributeError):
        return None
    return detail if isinstance(detail, str) else None


def _checked_id(document_id: str) -> str:
    """Accept only a UUID, so model input can never change the URL path (for example '../users')."""
    try:
        return str(uuid.UUID(document_id))
    except ValueError as exc:
        raise FreightLensError(f"{document_id!r} is not a valid document id.") from exc


def _as_list(data: Any) -> list[JSONObject]:
    if not isinstance(data, list):
        raise FreightLensError("FreightLens sent an unexpected response.")
    return data


def _as_object(data: Any) -> JSONObject:
    if not isinstance(data, dict):
        raise FreightLensError("FreightLens sent an unexpected response.")
    return data
