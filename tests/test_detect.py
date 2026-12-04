from __future__ import annotations

from datetime import UTC, datetime, timedelta

from llm_key_watchdog.config import default_config
from llm_key_watchdog.demo import DEMO_NOW, synthetic_config, synthetic_samples
from llm_key_watchdog.detect.engine import detect
from llm_key_watchdog.models import UsageSample
from llm_key_watchdog.store import Store


def test_synthetic_spike_first_seen_off_hours_and_budget() -> None:
    config = synthetic_config()
    store = Store(":memory:")
    alerts = detect(config, store, synthetic_samples(), DEMO_NOW)
    kinds = {alert.kind for alert in alerts}
    assert "token_spike" in kinds
    assert "spend_spike" in kinds
    assert "first_seen_model" in kinds
    assert "off_hours" in kinds
    assert "budget" in kinds
    models = {alert.model for alert in alerts if alert.kind == "first_seen_model"}
    assert models == {"gpt-leak-sim"}
    spike = next(alert for alert in alerts if alert.kind == "token_spike")
    assert spike.severity == "critical"
    assert spike.key_id == "key_synth"
    store.close()


def test_second_pass_does_not_rescore_the_same_bucket() -> None:
    config = synthetic_config()
    store = Store(":memory:")
    samples = synthetic_samples()
    first = detect(config, store, samples, DEMO_NOW)
    second = detect(config, store, samples, DEMO_NOW)
    assert first
    assert second == []
    store.close()


def test_open_bucket_is_ignored() -> None:
    config = default_config()
    now = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
    sample = UsageSample(
        provider="openai",
        bucket_start=now - timedelta(minutes=30),
        bucket_end=now + timedelta(minutes=30),
        kind="usage",
        project_id="proj",
        key_id="key",
        model="gpt-4.1",
        total_tokens=9_000_000,
        cost_usd=80,
    )
    store = Store(":memory:")
    assert detect(config, store, [sample], now) == []
    store.close()


def test_warmup_suppresses_first_seen() -> None:
    config = synthetic_config()
    short = [sample for sample in synthetic_samples() if sample.bucket_start >= DEMO_NOW - timedelta(hours=5)]
    store = Store(":memory:")
    alerts = detect(config, store, short, DEMO_NOW)
    assert "first_seen_model" not in {alert.kind for alert in alerts}
    store.close()
