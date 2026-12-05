"""HTTP client used by provider adapters and notifiers."""

from __future__ import annotations

from collections.abc import Mapping

import httpx

from llm_key_watchdog import __version__
from llm_key_watchdog.errors import ProviderError


def make_client() -> httpx.Client:
    return httpx.Client(
        timeout=30.0,
        headers={"User-Agent": f"llm-key-watchdog/{__version__}"},
    )


def send(
    client: httpx.Client,
    method: str,
    url: str,
    *,
    provider: str,
    label: str,
    headers: Mapping[str, str] | None = None,
    params: tuple[tuple[str, str], ...] | None = None,
    json_body: Mapping[str, str] | None = None,
) -> httpx.Response:
    """Perform one request. Network failures become ProviderError and omit the URL."""

    try:
        return client.request(method, url, headers=headers, params=params, json=json_body)
    except httpx.TimeoutException as exc:
        raise ProviderError(f"{provider} {label} timed out") from exc
    except httpx.RequestError as exc:
        raise ProviderError(f"{provider} {label} request failed ({exc.__class__.__name__})") from exc


def body_json(response: httpx.Response, *, provider: str, label: str) -> object:
    try:
        return response.json()
    except ValueError as exc:
        raise ProviderError(f"{provider} {label} returned a body that is not JSON") from exc
