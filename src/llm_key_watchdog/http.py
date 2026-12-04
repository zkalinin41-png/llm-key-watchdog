"""HTTP client used by provider adapters and notifiers."""

from __future__ import annotations

import httpx

from llm_key_watchdog import __version__


def make_client() -> httpx.Client:
    return httpx.Client(
        timeout=30.0,
        headers={"User-Agent": f"llm-key-watchdog/{__version__}"},
    )
