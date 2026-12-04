"""Offline scenario. Every number here is synthetic."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

from llm_key_watchdog.config import AppConfig, BudgetRule, EnforceTarget, default_config
from llm_key_watchdog.models import UsageSample

DEMO_NOW = datetime(2026, 12, 4, 9, 0, tzinfo=UTC)
_SPIKE_START = datetime(2026, 12, 4, 8, 0, tzinfo=UTC)


def synthetic_config(base: AppConfig | None = None) -> AppConfig:
    """A self-contained config. Provider adapters and notifiers stay disabled."""
    config = base or default_config()
    detect = replace(
        config.detect,
        method="median_mad",
        min_baseline_points=8,
        min_absolute_tokens=10_000,
        min_absolute_usd=1.0,
        budgets=(BudgetRule(metric="spend_usd", window="day", amount=25.0),),
        first_seen_warmup_buckets=24,
        off_hours=replace(config.detect.off_hours, enabled=True, timezone="America/New_York"),
    )
    enforce = replace(
        config.enforce,
        enabled=True,
        live=False,
        openai_action="delete_key",
        kinds=("token_spike", "spend_spike", "budget"),
        min_severity="high",
        targets=(EnforceTarget(provider="openai", project_id="proj_synth", key_id="key_synth"),),
    )
    return replace(
        config,
        state_path=":memory:",
        openai=replace(config.openai, enabled=False),
        anthropic=replace(config.anthropic, enabled=False),
        bedrock=replace(config.bedrock, enabled=False),
        slack=replace(config.slack, enabled=False),
        telegram=replace(config.telegram, enabled=False),
        webhook=replace(config.webhook, enabled=False),
        email=replace(config.email, enabled=False),
        detect=detect,
        enforce=enforce,
    )


def synthetic_samples() -> list[UsageSample]:
    """36 quiet hours, then one off-hours spike on the same key and a new model."""
    samples: list[UsageSample] = []
    for age in range(36, 0, -1):
        start = _SPIKE_START - timedelta(hours=age)
        samples.append(
            _sample(
                start,
                model="gpt-4.1",
                total_tokens=100_000,
                cost_usd=0.50,
            )
        )
    samples.append(
        _sample(
            _SPIKE_START,
            model="gpt-4.1",
            total_tokens=6_000_000,
            cost_usd=64.0,
        )
    )
    samples.append(
        _sample(
            _SPIKE_START,
            model="gpt-leak-sim",
            total_tokens=2_000_000,
            cost_usd=20.0,
        )
    )
    return samples


def _sample(start: datetime, *, model: str, total_tokens: int, cost_usd: float) -> UsageSample:
    return UsageSample(
        provider="openai",
        bucket_start=start,
        bucket_end=start + timedelta(hours=1),
        kind="usage",
        project_id="proj_synth",
        key_id="key_synth",
        model=model,
        input_tokens=total_tokens // 2,
        output_tokens=total_tokens - total_tokens // 2,
        total_tokens=total_tokens,
        requests=40 if total_tokens == 100_000 else 4000,
        cost_usd=cost_usd,
    )
