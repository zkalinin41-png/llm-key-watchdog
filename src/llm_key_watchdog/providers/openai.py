"""OpenAI organization Usage and Costs admin APIs.

Docs:
https://developers.openai.com/api/reference/resources/admin/subresources/organization/subresources/usage/

* ``GET /v1/organization/usage/completions`` supports bucket widths ``1m``, ``1h``,
  and ``1d``. This adapter groups by ``project_id``, ``api_key_id``, and ``model``.
* ``GET /v1/organization/costs`` supports ``1d`` only. ``amount.value`` is the
  cost in the named currency. The official cookbook example uses ``usd``.
* Both endpoints use an organization Admin API key as a bearer token.
* The Admin API reference does not publish a numeric freshness SLA. This
  adapter drops a bucket whose ``end_time`` is still in the future so a partial
  bucket is not compared with closed ones.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx

from llm_key_watchdog.config import HttpProviderConfig, resolve_secret
from llm_key_watchdog.errors import ProviderError
from llm_key_watchdog.http import body_json, send
from llm_key_watchdog.models import FetchResult, UsageSample
from llm_key_watchdog.parsing import as_dict, as_float, as_int, as_list, json_object, opt_str

_USAGE_LIMIT = {"1m": "1440", "1h": "168", "1d": "31"}
_MAX_PAGES = 30


class OpenAIProvider:
    name = "openai"

    def __init__(self, config: HttpProviderConfig, client: httpx.Client) -> None:
        self._config = config
        self._client = client

    def fetch(self, *, start: datetime, end: datetime, now: datetime) -> FetchResult:
        key = resolve_secret(self._config.admin_key, self._config.admin_key_env)
        if not key:
            raise ProviderError(
                f"{self._config.admin_key_env} is not set. "
                "OpenAI usage and costs require an organization Admin API key."
            )
        headers = {"Authorization": f"Bearer {key}"}
        result = FetchResult()
        usage = self._pages(
            "/organization/usage/completions",
            headers,
            self._usage_params(start, end),
        )
        result.samples.extend(self._usage_samples(usage, now))
        cost_params = self._cost_params(start, end)
        costs = self._pages("/organization/costs", headers, cost_params)
        result.samples.extend(self._cost_samples(costs, now, result))
        return result

    def _usage_params(self, start: datetime, end: datetime) -> list[tuple[str, str]]:
        width = self._config.bucket_width
        params = [
            ("start_time", str(int(start.timestamp()))),
            ("end_time", str(int(end.timestamp()))),
            ("bucket_width", width),
            ("limit", _USAGE_LIMIT[width]),
        ]
        for field in ("project_id", "api_key_id", "model"):
            params.append(("group_by", field))
        return params

    def _cost_params(self, start: datetime, end: datetime) -> list[tuple[str, str]]:
        params = [
            ("start_time", str(int(start.timestamp()))),
            ("end_time", str(int(end.timestamp()))),
            ("bucket_width", "1d"),
            ("limit", "180"),
        ]
        for field in ("project_id", "api_key_id", "model"):
            params.append(("group_by", field))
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
                provider="OpenAI",
                label=path,
                headers=headers,
                params=tuple(query),
            )
            if response.status_code != 200:
                raise ProviderError(f"OpenAI {path} returned HTTP {response.status_code}: {_safe_body(response)}")
            body = json_object(body_json(response, provider="OpenAI", label=path), field=path)
            pages.append(body)
            if not body.get("has_more"):
                return pages
            token = body.get("next_page")
            if not isinstance(token, str) or not token:
                return pages
            query = [(key, value) for key, value in params if key != "page"]
            query.append(("page", token))
        raise ProviderError(f"OpenAI {path} pagination exceeded {_MAX_PAGES} pages")

    def _usage_samples(self, pages: list[dict[str, Any]], now: datetime) -> list[UsageSample]:
        samples: list[UsageSample] = []
        for page in pages:
            for bucket in as_list(page.get("data", []), field="data"):
                item = as_dict(bucket, field="bucket")
                start = _unix(item.get("start_time"), field="start_time")
                end = _unix(item.get("end_time"), field="end_time")
                if end > now:
                    continue
                for raw in as_list(item.get("results", []), field="results"):
                    row = as_dict(raw, field="result")
                    input_tokens = as_int(row.get("input_tokens"), field="input_tokens")
                    output_tokens = as_int(row.get("output_tokens"), field="output_tokens")
                    samples.append(
                        UsageSample(
                            provider=self.name,
                            bucket_start=start,
                            bucket_end=end,
                            kind="usage",
                            project_id=opt_str(row, "project_id"),
                            key_id=opt_str(row, "api_key_id"),
                            model=opt_str(row, "model"),
                            input_tokens=input_tokens,
                            output_tokens=output_tokens,
                            total_tokens=input_tokens + output_tokens,
                            requests=as_int(row.get("num_model_requests"), field="num_model_requests"),
                        )
                    )
        return samples

    def _cost_samples(
        self,
        pages: list[dict[str, Any]],
        now: datetime,
        result: FetchResult,
    ) -> list[UsageSample]:
        totals: dict[tuple[datetime, datetime, str, str, str], float] = {}
        for page in pages:
            for bucket in as_list(page.get("data", []), field="data"):
                item = as_dict(bucket, field="bucket")
                start = _unix(item.get("start_time"), field="start_time")
                end = _unix(item.get("end_time"), field="end_time")
                if end > now:
                    continue
                for raw in as_list(item.get("results", []), field="results"):
                    row = as_dict(raw, field="result")
                    amount = as_dict(row.get("amount"), field="amount")
                    currency = opt_str(amount, "currency").lower()
                    if currency != "usd":
                        result.warnings.append(f"OpenAI cost row in {currency or 'unknown currency'} was skipped")
                        continue
                    key = (
                        start,
                        end,
                        opt_str(row, "project_id"),
                        opt_str(row, "api_key_id"),
                        opt_str(row, "model"),
                    )
                    totals[key] = totals.get(key, 0.0) + as_float(amount.get("value"), field="value")
        return [
            UsageSample(
                provider=self.name,
                bucket_start=start,
                bucket_end=end,
                kind="cost",
                project_id=project_id,
                key_id=key_id,
                model=model,
                cost_usd=value,
            )
            for (start, end, project_id, key_id, model), value in totals.items()
        ]


def _unix(value: object, *, field: str) -> datetime:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ProviderError(f"OpenAI {field} is not a unix timestamp")
    return datetime.fromtimestamp(value, tz=UTC)


def _safe_body(response: httpx.Response) -> str:
    text = response.text.replace("\n", " ")
    return text[:180]
