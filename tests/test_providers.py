from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from llm_key_watchdog.config import BedrockConfig, HttpProviderConfig
from llm_key_watchdog.errors import ProviderError
from llm_key_watchdog.providers.anthropic import (
    ANTHROPIC_BETA,
    ANTHROPIC_VERSION,
    AnthropicProvider,
    cents_to_usd,
)
from llm_key_watchdog.providers.bedrock import BedrockProvider
from llm_key_watchdog.providers.openai import OpenAIProvider
from tests.conftest import FIXTURES

NOW = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)


def _openai_config() -> HttpProviderConfig:
    return HttpProviderConfig(
        enabled=True,
        bucket_width="1h",
        lookback_hours=72,
        base_url="https://api.openai.com/v1",
        admin_key_env="OPENAI_ADMIN_KEY",
        admin_key="test-admin-key",
    )


def _anthropic_config() -> HttpProviderConfig:
    return HttpProviderConfig(
        enabled=True,
        bucket_width="1h",
        lookback_hours=72,
        base_url="https://api.anthropic.com",
        admin_key_env="ANTHROPIC_ADMIN_KEY",
        admin_key="test-admin-key",
    )


def test_cents_to_usd_uses_the_documented_example() -> None:
    assert cents_to_usd("41280.000000") == 412.8


def test_openai_usage_and_costs_from_fixtures() -> None:
    pages = {
        "usage": [
            json.loads((FIXTURES / "openai/usage_page_1.json").read_text(encoding="utf-8")),
            json.loads((FIXTURES / "openai/usage_page_2.json").read_text(encoding="utf-8")),
        ],
        "costs": [json.loads((FIXTURES / "openai/costs.json").read_text(encoding="utf-8"))],
    }
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        assert request.headers["authorization"] == "Bearer test-admin-key"
        if request.url.path.endswith("/usage/completions"):
            assert request.url.params.get_list("group_by") == ["project_id", "api_key_id", "model"]
            body = pages["usage"][0 if "page" not in request.url.params else 1]
            return httpx.Response(200, json=body)
        assert request.url.path.endswith("/costs")
        assert request.url.params["bucket_width"] == "1d"
        return httpx.Response(200, json=pages["costs"][0])

    client = httpx.Client(transport=httpx.MockTransport(handler))
    result = OpenAIProvider(_openai_config(), client).fetch(
        start=NOW - timedelta(hours=48),
        end=NOW,
        now=NOW,
    )
    client.close()
    usage = [sample for sample in result.samples if sample.kind == "usage"]
    costs = [sample for sample in result.samples if sample.kind == "cost"]
    assert [sample.total_tokens for sample in usage] == [1250, 25]
    assert usage[0].project_id == "proj_abc"
    assert usage[0].key_id == "key_abc"
    assert len(costs) == 1
    assert costs[0].cost_usd == 1.5
    assert costs[0].total_tokens is None
    assert len(seen) == 3


def test_anthropic_headers_watermark_and_cents() -> None:
    usage = json.loads((FIXTURES / "anthropic/usage.json").read_text(encoding="utf-8"))
    cost = json.loads((FIXTURES / "anthropic/cost.json").read_text(encoding="utf-8"))

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["x-api-key"] == "test-admin-key"
        assert request.headers["anthropic-version"] == ANTHROPIC_VERSION
        assert request.headers["anthropic-beta"] == ANTHROPIC_BETA
        assert request.url.params.get_list("group_by[]") == [
            "model",
            "api_key_id",
            "workspace_id",
            "inference_geo",
        ]
        if request.url.path.endswith("/usage"):
            return httpx.Response(200, json=usage)
        return httpx.Response(200, json=cost)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    result = AnthropicProvider(_anthropic_config(), client).fetch(
        start=datetime(2026, 12, 1, tzinfo=UTC),
        end=NOW,
        now=NOW,
    )
    client.close()
    tokens = [sample for sample in result.samples if sample.total_tokens is not None]
    spends = [sample for sample in result.samples if sample.cost_usd is not None]
    assert len(tokens) == 1
    assert tokens[0].total_tokens == 175
    assert tokens[0].region == "us"
    assert tokens[0].key_id == "apikey_synth"
    assert len(spends) == 1
    assert spends[0].cost_usd == 412.8


class _CloudWatch:
    def list_metrics(self, **kwargs: Any) -> dict[str, Any]:
        assert kwargs["Namespace"] == "AWS/Bedrock"
        assert kwargs["MetricName"] == "Invocations"
        return {
            "Metrics": [
                {
                    "Namespace": "AWS/Bedrock",
                    "MetricName": "Invocations",
                    "Dimensions": [{"Name": "ModelId", "Value": "anthropic.claude-sonnet"}],
                }
            ]
        }

    def get_metric_data(self, **kwargs: Any) -> dict[str, Any]:
        names = [query["MetricStat"]["Metric"]["MetricName"] for query in kwargs["MetricDataQueries"]]
        assert names == ["Invocations", "InputTokenCount", "OutputTokenCount"]
        assert kwargs["MetricDataQueries"][0]["MetricStat"]["Stat"] == "Sum"
        stamp = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
        return {
            "MetricDataResults": [
                {"Id": "invocations", "Timestamps": [stamp], "Values": [12]},
                {"Id": "input_tokens", "Timestamps": [stamp], "Values": [1000]},
                {"Id": "output_tokens", "Timestamps": [stamp], "Values": [50]},
            ]
        }


class _CostExplorer:
    def get_cost_and_usage(self, **kwargs: Any) -> dict[str, Any]:
        assert kwargs["Granularity"] == "DAILY"
        assert kwargs["Metrics"] == ["UnblendedCost"]
        group_by = kwargs["GroupBy"]
        assert group_by[0] == {"Type": "PRODUCT_ATTRIBUTE", "Key": "model"}
        assert group_by[1] == {"Type": "DIMENSION", "Key": "REGION"}
        assert "Filter" not in kwargs
        assert kwargs["TimePeriod"]["Start"] >= "2026-09-01"
        return {
            "ResultsByTime": [
                {
                    "TimePeriod": {"Start": "2026-12-03", "End": "2026-12-04"},
                    "Groups": [
                        {
                            "Keys": ["model$Claude Sonnet 5", "us-east-1"],
                            "Metrics": {"UnblendedCost": {"Amount": "3.50", "Unit": "USD"}},
                        }
                    ],
                }
            ]
        }


def test_bedrock_metrics_and_cost_explorer() -> None:
    config = BedrockConfig(
        enabled=True,
        regions=("us-east-1",),
        period_seconds=300,
        lookback_hours=24,
        cost_explorer=True,
        max_models=10,
    )
    clients = {"cloudwatch": _CloudWatch(), "ce": _CostExplorer()}

    def factory(service: str, region: str) -> Any:
        assert region in {"us-east-1"}
        return clients[service]

    result = BedrockProvider(config, factory).fetch(
        start=NOW - timedelta(hours=24),
        end=NOW,
        now=NOW,
    )
    metrics = [sample for sample in result.samples if sample.kind == "metric"]
    costs = [sample for sample in result.samples if sample.kind == "cost"]
    assert len(metrics) == 1
    assert metrics[0].model == "anthropic.claude-sonnet"
    assert metrics[0].total_tokens == 1050
    assert metrics[0].invocations == 12
    assert metrics[0].region == "us-east-1"
    assert len(costs) == 1
    assert costs[0].model == "Claude Sonnet 5"
    assert costs[0].cost_usd == 3.5
    assert costs[0].region == "us-east-1"


def test_openai_status_timeout_and_body_errors() -> None:
    for status in (401, 429, 500):

        def handler(request: httpx.Request, code: int = status) -> httpx.Response:
            return httpx.Response(code, json={"error": "nope"})

        client = httpx.Client(transport=httpx.MockTransport(handler))
        with pytest.raises(ProviderError, match=f"HTTP {status}") as caught:
            OpenAIProvider(_openai_config(), client).fetch(start=NOW - timedelta(hours=1), end=NOW, now=NOW)
        client.close()
        assert "test-admin-key" not in str(caught.value)

    def timed_out(request: httpx.Request) -> httpx.Response:
        raise httpx.TimeoutException("slow", request=request)

    client = httpx.Client(transport=httpx.MockTransport(timed_out))
    with pytest.raises(ProviderError, match="timed out"):
        OpenAIProvider(_openai_config(), client).fetch(start=NOW - timedelta(hours=1), end=NOW, now=NOW)
    client.close()

    def garbage(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"not-json")

    client = httpx.Client(transport=httpx.MockTransport(garbage))
    with pytest.raises(ProviderError, match="not JSON"):
        OpenAIProvider(_openai_config(), client).fetch(start=NOW - timedelta(hours=1), end=NOW, now=NOW)
    client.close()


def test_anthropic_http_400() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, text="organization is hipaa")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(ProviderError, match="HTTP 400") as caught:
        AnthropicProvider(_anthropic_config(), client).fetch(start=NOW - timedelta(hours=1), end=NOW, now=NOW)
    client.close()
    assert "test-admin-key" not in str(caught.value)


def test_bedrock_access_denied_and_missing_credentials() -> None:
    class ClientError(Exception):
        def __init__(self) -> None:
            super().__init__("denied")
            self.response = {"Error": {"Code": "AccessDenied"}}

    class Denied:
        def list_metrics(self, **kwargs: object) -> dict[str, object]:
            raise ClientError()

    config = BedrockConfig(True, ("us-east-1",), 300, 24, False, 10)
    with pytest.raises(ProviderError, match="list_metrics returned AccessDenied"):
        BedrockProvider(config, lambda service, region: Denied()).fetch(
            start=NOW - timedelta(hours=1),
            end=NOW,
            now=NOW,
        )

    class NoCredentialsError(Exception):
        pass

    def factory(service: str, region: str) -> object:
        raise NoCredentialsError("no creds")

    with pytest.raises(ProviderError, match="cloudwatch client failed \\(NoCredentialsError\\)") as caught:
        BedrockProvider(config, factory).fetch(start=NOW - timedelta(hours=1), end=NOW, now=NOW)
    assert "no creds" not in str(caught.value)


def test_cost_explorer_client_error_is_a_warning() -> None:
    class ClientError(Exception):
        def __init__(self) -> None:
            super().__init__("denied")
            self.response = {"Error": {"Code": "AccessDeniedException"}}

    class QuietWatch:
        def list_metrics(self, **kwargs: object) -> dict[str, list[object]]:
            return {"Metrics": []}

        def get_metric_data(self, **kwargs: object) -> dict[str, list[object]]:
            return {"MetricDataResults": []}

    class DeniedCost:
        def get_cost_and_usage(self, **kwargs: object) -> dict[str, object]:
            raise ClientError()

    config = BedrockConfig(True, ("us-east-1",), 300, 24, True, 10)

    def factory(service: str, region: str) -> object:
        return DeniedCost() if service == "ce" else QuietWatch()

    result = BedrockProvider(config, factory).fetch(start=NOW - timedelta(days=3), end=NOW, now=NOW)
    assert result.samples == []
    assert any("AccessDeniedException" in warning for warning in result.warnings)
