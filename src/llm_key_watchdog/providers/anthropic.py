"""Anthropic Usage and Cost Analytics admin API.

Docs: https://platform.claude.com/docs/en/manage-claude/usage-cost-analytics-api

* ``GET /v1/organizations/analytics/usage``
* ``GET /v1/organizations/analytics/cost``
* Every request sends ``anthropic-version: 2026-10-21`` and
  ``anthropic-beta: analytics-usage-cost-2026-08-24``.
* Cost ``amount`` is a decimal string in fractional cents. The docs' example
  ``"41280.000000"`` is $412.80, so this adapter divides by 100.
* ``amount`` is post-discount and pre-credit. It is not the invoice total.
* Data typically refreshes within 4 hours and can take up to 24 hours.
  Rows that end after ``data_refreshed_at`` are dropped.
* A request spans at most 31 days, and at most 24 hours when the bucket is
  ``1m``. ``starting_at`` must be on or after 2026-01-01.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from llm_key_watchdog.config import HttpProviderConfig, resolve_secret
from llm_key_watchdog.errors import ProviderError
from llm_key_watchdog.http import body_json, send
from llm_key_watchdog.models import FetchResult, UsageSample
from llm_key_watchdog.parsing import as_dict, as_int, as_list, json_object, opt_str

ANTHROPIC_VERSION = "2026-10-21"
ANTHROPIC_BETA = "analytics-usage-cost-2026-08-24"
_EARLIEST = datetime(2026, 1, 1, tzinfo=UTC)
_MAX_PAGES = 40


def cents_to_usd(amount: str) -> float:
    """Convert an analytics cost amount in fractional cents to US dollars."""
    return float(amount) / 100.0


class AnthropicProvider:
    name = "anthropic"

    def __init__(self, config: HttpProviderConfig, client: httpx.Client) -> None:
        self._config = config
        self._client = client

    def fetch(self, *, start: datetime, end: datetime, now: datetime) -> FetchResult:
        key = resolve_secret(self._config.admin_key, self._config.admin_key_env)
        if not key:
            raise ProviderError(
                f"{self._config.admin_key_env} is not set. "
                "Anthropic analytics requires an Admin API key (or another admin credential)."
            )
        result = FetchResult()
        clamped = max(start, _EARLIEST)
        if clamped >= end:
            result.warnings.append("Anthropic analytics only accepts starting_at on or after 2026-01-01")
            return result
        if clamped > start:
            result.warnings.append("Anthropic lookback was clamped to 2026-01-01")
        headers = {
            "x-api-key": key,
            "anthropic-version": ANTHROPIC_VERSION,
            "anthropic-beta": ANTHROPIC_BETA,
        }
        for window_start, window_end in _windows(clamped, end, self._config.bucket_width):
            usage = self._pages(
                "/v1/organizations/analytics/usage",
                headers,
                self._params(window_start, window_end),
            )
            result.samples.extend(self._usage_samples(usage, now, result))
            costs = self._pages(
                "/v1/organizations/analytics/cost",
                headers,
                self._params(window_start, window_end),
            )
            result.samples.extend(self._cost_samples(costs, now, result))
        return result

    def _params(self, start: datetime, end: datetime) -> list[tuple[str, str]]:
        params = [
            ("starting_at", _stamp(start)),
            ("ending_at", _stamp(end)),
            ("time_bucket_width", self._config.bucket_width),
            ("order_by", "time"),
            ("order", "asc"),
            ("limit", "1000"),
        ]
        for field in ("model", "api_key_id", "workspace_id", "inference_geo"):
            params.append(("group_by[]", field))
        return params

    def _pages(
        self,
        path: str,
        headers: dict[str, str],
        params: list[tuple[str, str]],
    ) -> list[dict[str, Any]]:
        pages: list[dict[str, Any]] = []
        query = list(params)
        for _ in range(_MAX_PAGES):
            response = send(
                self._client,
                "GET",
                f"{self._config.base_url}{path}",
                provider="Anthropic",
                label=path,
                headers=headers,
                params=tuple(query),
            )
            if response.status_code != 200:
                raise ProviderError(f"Anthropic {path} returned HTTP {response.status_code}: {_safe_body(response)}")
            body = json_object(body_json(response, provider="Anthropic", label=path), field=path)
            pages.append(body)
            if not body.get("has_more"):
                return pages
            token = body.get("next_page")
            if not isinstance(token, str) or not token:
                return pages
            query = [(key, value) for key, value in params if key != "page"]
            query.append(("page", token))
        raise ProviderError(f"Anthropic {path} pagination exceeded {_MAX_PAGES} pages")

    def _usage_samples(
        self,
        pages: list[dict[str, Any]],
        now: datetime,
        result: FetchResult,
    ) -> list[UsageSample]:
        samples: list[UsageSample] = []
        for page in pages:
            watermark = _watermark(page, result)
            for raw in as_list(page.get("data", []), field="data"):
                row = as_dict(raw, field="row")
                start = _rfc3339(opt_str(row, "starting_at"), field="starting_at")
                end = _rfc3339(opt_str(row, "ending_at"), field="ending_at")
                if end > now or (watermark is not None and end > watermark):
                    continue
                group = as_dict(row.get("group") or {}, field="group")
                usage = as_dict(row.get("usage") or {}, field="usage")
                output_tokens = as_int(usage.get("output_tokens"), field="output_tokens")
                total = usage.get("total_tokens")
                total_tokens = (
                    as_int(total, field="total_tokens") if total is not None else _input_tokens(usage) + output_tokens
                )
                samples.append(
                    UsageSample(
                        provider=self.name,
                        bucket_start=start,
                        bucket_end=end,
                        kind="usage",
                        project_id=opt_str(group, "workspace_id"),
                        key_id=opt_str(group, "api_key_id"),
                        model=opt_str(group, "model"),
                        region=opt_str(group, "inference_geo"),
                        input_tokens=_input_tokens(usage),
                        output_tokens=output_tokens,
                        total_tokens=total_tokens,
                        requests=as_int(usage.get("requests"), field="requests"),
                    )
                )
        return samples

    def _cost_samples(
        self,
        pages: list[dict[str, Any]],
        now: datetime,
        result: FetchResult,
    ) -> list[UsageSample]:
        samples: list[UsageSample] = []
        for page in pages:
            watermark = _watermark(page, result)
            for raw in as_list(page.get("data", []), field="data"):
                row = as_dict(raw, field="row")
                start = _rfc3339(opt_str(row, "starting_at"), field="starting_at")
                end = _rfc3339(opt_str(row, "ending_at"), field="ending_at")
                if end > now or (watermark is not None and end > watermark):
                    continue
                group = as_dict(row.get("group") or {}, field="group")
                cost = as_dict(row.get("cost") or {}, field="cost")
                currency = opt_str(cost, "currency").upper() or "USD"
                if currency != "USD":
                    result.warnings.append(f"Anthropic cost row in {currency} was skipped")
                    continue
                amount = cost.get("amount")
                if not isinstance(amount, str):
                    raise ProviderError("Anthropic cost.amount is not a string")
                samples.append(
                    UsageSample(
                        provider=self.name,
                        bucket_start=start,
                        bucket_end=end,
                        kind="cost",
                        project_id=opt_str(group, "workspace_id"),
                        key_id=opt_str(group, "api_key_id"),
                        model=opt_str(group, "model"),
                        region=opt_str(group, "inference_geo"),
                        cost_usd=cents_to_usd(amount),
                        requests=as_int(cost.get("requests"), field="requests"),
                    )
                )
        return samples


def _input_tokens(usage: dict[str, Any]) -> int:
    cache = usage.get("cache_creation") or {}
    cache_map = as_dict(cache, field="cache_creation") if cache else {}
    return (
        as_int(usage.get("uncached_input_tokens"), field="uncached_input_tokens")
        + as_int(usage.get("cache_read_input_tokens"), field="cache_read_input_tokens")
        + as_int(cache_map.get("ephemeral_1h_input_tokens"), field="ephemeral_1h_input_tokens")
        + as_int(cache_map.get("ephemeral_5m_input_tokens"), field="ephemeral_5m_input_tokens")
    )


def _watermark(page: dict[str, Any], result: FetchResult) -> datetime | None:
    raw = page.get("data_refreshed_at")
    if raw is None:
        if not page.get("data"):
            message = "Anthropic analytics data_refreshed_at is null and this page is empty"
            if message not in result.warnings:
                result.warnings.append(message)
        return None
    if not isinstance(raw, str):
        raise ProviderError("Anthropic data_refreshed_at is not a string")
    return _rfc3339(raw, field="data_refreshed_at")


def _windows(start: datetime, end: datetime, width: str) -> list[tuple[datetime, datetime]]:
    span = timedelta(hours=24) if width == "1m" else timedelta(days=31)
    windows: list[tuple[datetime, datetime]] = []
    cursor = start
    while cursor < end:
        nxt = min(cursor + span, end)
        windows.append((cursor, nxt))
        cursor = nxt
    return windows


def _stamp(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _rfc3339(value: str, *, field: str) -> datetime:
    if not value:
        raise ProviderError(f"Anthropic {field} is empty")
    text = value.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ProviderError(f"Anthropic {field} is not RFC3339") from exc
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _safe_body(response: httpx.Response) -> str:
    return response.text.replace("\n", " ")[:180]
