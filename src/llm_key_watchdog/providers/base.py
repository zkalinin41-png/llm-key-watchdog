"""The one interface every usage provider implements."""

from __future__ import annotations

from datetime import datetime
from typing import Protocol

from llm_key_watchdog.models import FetchResult


class UsageProvider(Protocol):
    name: str

    def fetch(self, *, start: datetime, end: datetime, now: datetime) -> FetchResult:
        """Return closed buckets in ``[start, end)``."""
