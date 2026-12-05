from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from llm_key_watchdog.cli import main
from llm_key_watchdog.config import BudgetRule, default_config
from llm_key_watchdog.forecast import format_forecast, project_month
from llm_key_watchdog.models import series_key, utc_stamp
from llm_key_watchdog.store import Store

NOW = datetime(2026, 12, 11, tzinfo=UTC)


def _config():
    config = default_config()
    return config


def _put(store: Store, provider: str, project: str, metric: str, when: datetime, value: float) -> None:
    store.upsert(series_key(provider, project, "k", "m", "", metric), utc_stamp(when), value)


def test_linear_month_pace_ignores_other_series() -> None:
    config = _config()
    store = Store(":memory:")
    _put(store, "openai", "proj", "spend_usd", datetime(2026, 12, 1, tzinfo=UTC), 100.0)
    _put(store, "openai", "proj", "total_tokens", datetime(2026, 12, 1, tzinfo=UTC), 9_000_000.0)
    _put(store, "openai", "proj", "spend_usd", datetime(2026, 11, 20, tzinfo=UTC), 999.0)
    _put(store, "anthropic", "other", "spend_usd", datetime(2026, 12, 1, tzinfo=UTC), 50.0)
    report = project_month(config, store, now=NOW)
    store.close()
    assert [(row.provider, row.project_id, row.stored_usd, row.projected_usd) for row in report.rows] == [
        ("anthropic", "other", 50.0, 155.0),
        ("openai", "proj", 100.0, 310.0),
    ]
    text = format_forecast(report)
    assert "forecast: 2026-12 timezone=UTC" in text
    assert "openai proj 100.00 310.00" in text
    assert "anthropic other 50.00 155.00" in text
    assert "total - 150.00 465.00" in text
    assert "999" not in text
    assert "No provider was called." in text


def test_local_month_boundary_and_day_budget() -> None:
    config = default_config()
    detect = config.detect
    config = replace(
        config,
        detect=replace(
            detect,
            off_hours=replace(detect.off_hours, timezone="America/New_York"),
            budgets=(BudgetRule(metric="spend_usd", window="day", amount=1.0),),
        ),
    )
    store = Store(":memory:")
    # 2026-12-01 04:00 UTC is still November in New York. 05:00 UTC is December.
    _put(store, "openai", "proj", "spend_usd", datetime(2026, 12, 1, 4, tzinfo=UTC), 80.0)
    _put(store, "openai", "proj", "spend_usd", datetime(2026, 12, 1, 5, tzinfo=UTC), 100.0)
    report = project_month(config, store, now=datetime(2026, 12, 11, 5, tzinfo=UTC))
    store.close()
    assert len(report.rows) == 1
    assert report.rows[0].stored_usd == 100.0
    assert report.rows[0].projected_usd == 310.0
    text = format_forecast(report)
    assert "timezone=America/New_York" in text
    assert "day budget 1.00 USD extended across 31 days is 31.00 USD per provider and project" in text
    assert "openai proj projected month-end is above that extended day budget" in text


def test_forecast_command_uses_the_database_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def boom() -> None:
        raise AssertionError("forecast tried to use the network")

    monkeypatch.setattr("llm_key_watchdog.http.make_client", boom)
    monkeypatch.setattr("llm_key_watchdog.cli.datetime", _Frozen)
    state = tmp_path / "state.sqlite"
    path = tmp_path / "watchdog.yaml"
    path.write_text(
        f"state_path: {state}\ndetect:\n  budgets:\n    - metric: spend_usd\n      window: day\n      amount: 1\n",
        encoding="utf-8",
    )
    store = Store(str(state))
    _put(store, "openai", "proj", "spend_usd", datetime(2026, 12, 1, tzinfo=UTC), 100.0)
    store.close()
    assert main(["forecast", "--config", str(path)]) == 0
    rendered = capsys.readouterr().out
    assert "openai proj 100.00 310.00" in rendered
    assert "openai proj projected month-end is above that extended day budget" in rendered


def test_forecast_missing_state_does_not_create_it(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    state = tmp_path / "missing" / "state.sqlite"
    path = tmp_path / "watchdog.yaml"
    path.write_text(f"state_path: {state}\n", encoding="utf-8")
    assert main(["forecast", "--config", str(path)]) == 2
    message = capsys.readouterr().err
    assert "Traceback" not in message
    assert f"state database not found: {state}" in message
    assert not state.exists()


class _Frozen(datetime):
    @classmethod
    def now(cls, tz: object = None) -> datetime:
        del tz
        return NOW
