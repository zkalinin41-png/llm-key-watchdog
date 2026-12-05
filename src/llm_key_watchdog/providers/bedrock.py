"""Amazon Bedrock usage from CloudWatch, plus optional Cost Explorer spend.

CloudWatch docs:
https://docs.aws.amazon.com/bedrock/latest/userguide/monitoring-runtime-metrics.html

The ``AWS/Bedrock`` namespace publishes ``Invocations``, ``InputTokenCount``,
and ``OutputTokenCount``. This adapter reads ``Sum`` for each ``ModelId``
dimension. AWS publishes the same metrics without ``ModelId`` as well, and
filtering by ``ModelId`` can undercount requests that fail before a model is
chosen. Those unscoped points are not mixed into the per-model series.

``ListMetrics`` can omit a new metric for up to 15 minutes, and it omits
metrics that have not reported in the past two weeks:
https://docs.aws.amazon.com/AmazonCloudWatch/latest/APIReference/API_ListMetrics.html

Service metrics are standard resolution (one minute). ``period_seconds`` must
be a multiple of 60. Credentials come from the boto3 default chain.

Cost Explorer is optional. ``GetCostAndUsage`` grouped by the Bedrock product
attribute ``model`` (and ``REGION``) is used instead of a ``SERVICE`` filter
of ``Amazon Bedrock``. The API reference says Bedrock costs can appear under
more than one service name, and that grouping by a product attribute limits
the result to supported services, of which Bedrock is currently the only one.
Product-attribute data is available for periods that start on or after
2026-09-01. Cost Explorer refreshes at least once every 24 hours, so it is not
the fast signal. CloudWatch is.

https://docs.aws.amazon.com/aws-cost-management/latest/APIReference/API_ProductAttributeValues.html
https://docs.aws.amazon.com/cost-management/latest/userguide/ce-what-is.html
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from llm_key_watchdog.config import BedrockConfig
from llm_key_watchdog.errors import ProviderError
from llm_key_watchdog.models import FetchResult, UsageSample

AwsFactory = Callable[[str, str], Any]
_PRODUCT_ATTRIBUTE_START = datetime(2026, 9, 1, tzinfo=UTC)
_MAX_PAGES = 20


class BedrockProvider:
    name = "bedrock"

    def __init__(self, config: BedrockConfig, factory: AwsFactory | None = None) -> None:
        self._config = config
        self._factory = factory or _default_factory

    def fetch(self, *, start: datetime, end: datetime, now: datetime) -> FetchResult:
        result = FetchResult()
        for region in self._config.regions:
            cloudwatch = _open_client(self._factory, "cloudwatch", region)
            models = _model_ids(cloudwatch, self._config.max_models, result, region)
            for model in models:
                payload = _invoke(
                    cloudwatch,
                    "get_metric_data",
                    MetricDataQueries=_queries(model, self._config.period_seconds),
                    StartTime=start,
                    EndTime=end,
                    ScanBy="TimestampAscending",
                )
                result.samples.extend(
                    _metric_samples(
                        payload,
                        region=region,
                        model=model,
                        period=self._config.period_seconds,
                        now=now,
                    )
                )
        if self._config.cost_explorer:
            result.samples.extend(self._costs(start, end, now, result))
        return result

    def _costs(
        self,
        start: datetime,
        end: datetime,
        now: datetime,
        result: FetchResult,
    ) -> list[UsageSample]:
        clamped = max(start, _PRODUCT_ATTRIBUTE_START)
        if clamped > start:
            result.warnings.append("Bedrock Cost Explorer lookback was clamped to 2026-09-01")
        start_day = clamped.astimezone(UTC).date()
        end_day = end.astimezone(UTC).date()
        if start_day >= end_day:
            result.warnings.append(
                "Bedrock Cost Explorer has no closed day in range "
                "(product attributes start on 2026-09-01; the current day is still open)"
            )
            return []
        client = _open_client(self._factory, "ce", "us-east-1")
        samples: list[UsageSample] = []
        token: str | None = None
        for _ in range(_MAX_PAGES):
            kwargs: dict[str, Any] = {
                "TimePeriod": {
                    "Start": start_day.isoformat(),
                    "End": end_day.isoformat(),
                },
                "Granularity": "DAILY",
                "Metrics": ["UnblendedCost"],
                "GroupBy": [
                    {"Type": "PRODUCT_ATTRIBUTE", "Key": "model"},
                    {"Type": "DIMENSION", "Key": "REGION"},
                ],
            }
            if token:
                kwargs["NextPageToken"] = token
            try:
                payload = client.get_cost_and_usage(**kwargs)
            except Exception as exc:
                if exc.__class__.__name__ != "ClientError":
                    raise
                code = _client_error_code(exc)
                result.warnings.append(f"Bedrock Cost Explorer {code} was skipped")
                return samples
            samples.extend(_cost_samples(payload, now))
            raw_token = payload.get("NextPageToken") if isinstance(payload, Mapping) else None
            token = raw_token if isinstance(raw_token, str) and raw_token else None
            if token is None:
                return samples
        result.warnings.append("Bedrock Cost Explorer pagination stopped early")
        return samples


def _default_factory(service: str, region: str) -> Any:
    import boto3  # type: ignore[import-untyped]

    return boto3.client(service, region_name=region)


def _queries(model: str, period: int) -> list[dict[str, Any]]:
    names = (
        ("invocations", "Invocations"),
        ("input_tokens", "InputTokenCount"),
        ("output_tokens", "OutputTokenCount"),
    )
    queries: list[dict[str, Any]] = []
    for query_id, metric_name in names:
        queries.append(
            {
                "Id": query_id,
                "MetricStat": {
                    "Metric": {
                        "Namespace": "AWS/Bedrock",
                        "MetricName": metric_name,
                        "Dimensions": [{"Name": "ModelId", "Value": model}],
                    },
                    "Period": period,
                    "Stat": "Sum",
                },
                "ReturnData": True,
            }
        )
    return queries


def _model_ids(client: Any, limit: int, result: FetchResult, region: str) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    token: str | None = None
    for _ in range(_MAX_PAGES):
        kwargs: dict[str, Any] = {"Namespace": "AWS/Bedrock", "MetricName": "Invocations"}
        if token:
            kwargs["NextToken"] = token
        page = _invoke(client, "list_metrics", **kwargs)
        if not isinstance(page, Mapping):
            raise ProviderError("CloudWatch ListMetrics did not return an object")
        metrics = page.get("Metrics", [])
        if not isinstance(metrics, list):
            raise ProviderError("CloudWatch ListMetrics Metrics is not a list")
        for metric in metrics:
            if not isinstance(metric, Mapping):
                continue
            dimensions = metric.get("Dimensions", [])
            if not isinstance(dimensions, list):
                continue
            for dimension in dimensions:
                if not isinstance(dimension, Mapping):
                    continue
                if dimension.get("Name") != "ModelId":
                    continue
                value = dimension.get("Value")
                if isinstance(value, str) and value and value not in seen:
                    seen.add(value)
                    found.append(value)
        raw_token = page.get("NextToken")
        token = raw_token if isinstance(raw_token, str) and raw_token else None
        if token is None:
            break
    if len(found) > limit:
        result.warnings.append(f"Bedrock {region} has {len(found)} models; only the first {limit} are read")
        return found[:limit]
    return found


def _metric_samples(
    payload: object,
    *,
    region: str,
    model: str,
    period: int,
    now: datetime,
) -> list[UsageSample]:
    if not isinstance(payload, Mapping):
        raise ProviderError("CloudWatch GetMetricData did not return an object")
    rows = payload.get("MetricDataResults", [])
    if not isinstance(rows, list):
        raise ProviderError("CloudWatch MetricDataResults is not a list")
    by_id: dict[str, dict[datetime, float]] = {}
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        query_id = row.get("Id")
        timestamps = row.get("Timestamps", [])
        values = row.get("Values", [])
        if not isinstance(query_id, str) or not isinstance(timestamps, list) or not isinstance(values, list):
            continue
        series: dict[datetime, float] = {}
        for stamp, value in zip(timestamps, values, strict=False):
            if isinstance(stamp, datetime) and isinstance(value, (int, float)) and not isinstance(value, bool):
                when = stamp if stamp.tzinfo else stamp.replace(tzinfo=UTC)
                series[when.astimezone(UTC)] = float(value)
        by_id[query_id] = series
    stamps = set().union(*(series.keys() for series in by_id.values())) if by_id else set()
    samples: list[UsageSample] = []
    for stamp in sorted(stamps, key=lambda item: item.timestamp()):
        end = stamp + timedelta(seconds=period)
        if end > now:
            continue
        input_tokens = int(by_id.get("input_tokens", {}).get(stamp, 0))
        output_tokens = int(by_id.get("output_tokens", {}).get(stamp, 0))
        invocations = int(by_id.get("invocations", {}).get(stamp, 0))
        samples.append(
            UsageSample(
                provider="bedrock",
                bucket_start=stamp,
                bucket_end=end,
                kind="metric",
                model=model,
                region=region,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                total_tokens=input_tokens + output_tokens,
                invocations=invocations,
                requests=invocations,
            )
        )
    return samples


def _cost_samples(payload: object, now: datetime) -> list[UsageSample]:
    if not isinstance(payload, Mapping):
        raise ProviderError("Cost Explorer did not return an object")
    blocks = payload.get("ResultsByTime", [])
    if not isinstance(blocks, list):
        raise ProviderError("Cost Explorer ResultsByTime is not a list")
    samples: list[UsageSample] = []
    for block in blocks:
        if not isinstance(block, Mapping):
            continue
        period = block.get("TimePeriod", {})
        if not isinstance(period, Mapping):
            continue
        start_text = period.get("Start")
        end_text = period.get("End")
        if not isinstance(start_text, str) or not isinstance(end_text, str):
            continue
        start = datetime.fromisoformat(start_text).replace(tzinfo=UTC)
        end = datetime.fromisoformat(end_text).replace(tzinfo=UTC)
        if end > now:
            continue
        groups = block.get("Groups", [])
        if not isinstance(groups, list):
            continue
        for group in groups:
            if not isinstance(group, Mapping):
                continue
            model, region = _group_labels(group.get("Keys", []))
            metrics = group.get("Metrics", {})
            if not isinstance(metrics, Mapping):
                continue
            money = metrics.get("UnblendedCost", {})
            if not isinstance(money, Mapping):
                continue
            amount = money.get("Amount")
            unit = money.get("Unit", "USD")
            if not isinstance(amount, str) or not isinstance(unit, str):
                continue
            if unit.upper() != "USD":
                continue
            samples.append(
                UsageSample(
                    provider="bedrock",
                    bucket_start=start,
                    bucket_end=end,
                    kind="cost",
                    model=model,
                    region=region,
                    cost_usd=float(amount),
                )
            )
    return samples


def _group_labels(keys: object) -> tuple[str, str]:
    model = ""
    region = ""
    if not isinstance(keys, list):
        return model, region
    for key in keys:
        if not isinstance(key, str):
            continue
        if key.startswith("model$"):
            model = key.split("$", 1)[1]
        elif "$" in key:
            continue
        else:
            region = key
    return model, region


def _is_aws_failure(exc: BaseException) -> bool:
    names = {cls.__name__ for cls in type(exc).__mro__}
    if "BotoCoreError" in names or "ClientError" in names:
        return True
    return type(exc).__name__ in {
        "NoCredentialsError",
        "PartialCredentialsError",
        "NoRegionError",
        "EndpointConnectionError",
        "ConnectTimeoutError",
        "ReadTimeoutError",
        "ClientError",
    }


def _open_client(factory: AwsFactory, service: str, region: str) -> Any:
    try:
        return factory(service, region)
    except ProviderError:
        raise
    except Exception as exc:
        if not _is_aws_failure(exc):
            raise
        if type(exc).__name__ == "ClientError" or "ClientError" in {cls.__name__ for cls in type(exc).__mro__}:
            raise ProviderError(f"Bedrock {service} client returned {_client_error_code(exc)}") from exc
        raise ProviderError(f"Bedrock {service} client failed ({type(exc).__name__})") from exc


def _invoke(client: Any, method: str, **kwargs: Any) -> Any:
    try:
        function = getattr(client, method)
        return function(**kwargs)
    except ProviderError:
        raise
    except Exception as exc:
        if not _is_aws_failure(exc):
            raise
        if type(exc).__name__ == "ClientError" or "ClientError" in {cls.__name__ for cls in type(exc).__mro__}:
            raise ProviderError(f"CloudWatch {method} returned {_client_error_code(exc)}") from exc
        raise ProviderError(f"CloudWatch {method} failed ({type(exc).__name__})") from exc


def _client_error_code(exc: BaseException) -> str:
    response = getattr(exc, "response", None)
    if isinstance(response, Mapping):
        error = response.get("Error", {})
        if isinstance(error, Mapping):
            code = error.get("Code")
            if isinstance(code, str):
                return code
    return exc.__class__.__name__
