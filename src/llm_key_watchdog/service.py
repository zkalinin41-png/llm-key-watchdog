"""One check: fetch, score, notify, and maybe dry-run the kill switch."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import httpx
from rich.console import Console

from llm_key_watchdog.config import AppConfig
from llm_key_watchdog.detect.engine import detect
from llm_key_watchdog.enforce.runner import enforce_mode, plan_actions, set_aws_factory
from llm_key_watchdog.errors import ProviderError
from llm_key_watchdog.http import make_client
from llm_key_watchdog.models import CheckReport, FetchResult, UsageSample
from llm_key_watchdog.notify.dispatch import Notifier, build_notifiers, dispatch
from llm_key_watchdog.providers.anthropic import AnthropicProvider
from llm_key_watchdog.providers.bedrock import AwsFactory as BedrockFactory
from llm_key_watchdog.providers.bedrock import BedrockProvider
from llm_key_watchdog.providers.openai import OpenAIProvider
from llm_key_watchdog.store import Store
from llm_key_watchdog.ui import render


def run_check(
    config: AppConfig,
    *,
    now: datetime | None = None,
    enforce_flag: bool = False,
    demo: bool = False,
    samples: list[UsageSample] | None = None,
    console: Console | None = None,
    http: httpx.Client | None = None,
    aws_factory: BedrockFactory | None = None,
    notifiers: list[Notifier] | None = None,
) -> CheckReport:
    clock = now or datetime.now(UTC)
    if clock.tzinfo is None:
        clock = clock.replace(tzinfo=UTC)
    report = CheckReport(synthetic=demo)
    store = Store(config.state_path)
    owns_http = http is None and not demo
    client = http if http is not None else (None if demo else make_client())
    try:
        if demo:
            report.providers = ["openai (synthetic)"]
            report.sample_count = len(samples or [])
            fetched = list(samples or [])
        else:
            if client is None:
                raise RuntimeError("HTTP client missing")
            fetched, names, errors, warnings = _fetch(config, client, clock, aws_factory)
            report.providers = names
            report.errors.extend(errors)
            report.warnings.extend(warnings)
            report.sample_count = len(fetched)
            if not names and not errors:
                report.errors.append(
                    "no providers enabled. Set providers.openai.enabled, "
                    "providers.anthropic.enabled, or providers.bedrock.enabled."
                )
        alerts = detect(config, store, fetched, clock)
        fresh = [alert for alert in alerts if store.remember_alert(alert)]
        report.alerts = fresh
        if fresh and not demo:
            built = notifiers
            if built is None and client is not None:
                built = build_notifiers(config, client)
            if built:
                report.warnings.extend(dispatch(built, fresh))
        mode = enforce_mode(config, enforce_flag=enforce_flag or demo, demo=demo)
        report.enforce_mode = mode
        if aws_factory is not None:
            set_aws_factory(aws_factory)
        else:
            set_aws_factory(None)
        report.actions = plan_actions(
            config,
            store,
            fresh,
            mode=mode,
            now=clock,
        )
    finally:
        if owns_http and client is not None:
            client.close()
        set_aws_factory(None)
        store.close()
    # Height is set with width so Rich keeps the width when stdout is not a tty.
    render(console or Console(width=140, height=48), report)
    return report


def _fetch(
    config: AppConfig,
    client: httpx.Client,
    now: datetime,
    aws_factory: BedrockFactory | None,
) -> tuple[list[UsageSample], list[str], list[str], list[str]]:
    samples: list[UsageSample] = []
    names: list[str] = []
    errors: list[str] = []
    warnings: list[str] = []
    if config.openai.enabled:
        names.append("openai")
        _collect(
            "openai",
            lambda: OpenAIProvider(config.openai, client).fetch(
                start=now - timedelta(hours=config.openai.lookback_hours),
                end=now,
                now=now,
            ),
            samples,
            errors,
            warnings,
        )
    if config.anthropic.enabled:
        names.append("anthropic")
        _collect(
            "anthropic",
            lambda: AnthropicProvider(config.anthropic, client).fetch(
                start=now - timedelta(hours=config.anthropic.lookback_hours),
                end=now,
                now=now,
            ),
            samples,
            errors,
            warnings,
        )
    if config.bedrock.enabled:
        names.append("bedrock")
        _collect(
            "bedrock",
            lambda: BedrockProvider(config.bedrock, aws_factory).fetch(
                start=now - timedelta(hours=config.bedrock.lookback_hours),
                end=now,
                now=now,
            ),
            samples,
            errors,
            warnings,
        )
    return samples, names, errors, warnings


def _collect(
    name: str,
    fetch: Callable[[], FetchResult],
    samples: list[UsageSample],
    errors: list[str],
    warnings: list[str],
) -> None:
    try:
        result = fetch()
    except ProviderError as exc:
        errors.append(f"{name}: {exc}")
        return
    except Exception as exc:
        errors.append(f"{name}: {exc.__class__.__name__}")
        return
    samples.extend(result.samples)
    warnings.extend(result.warnings)


def check_exit_code(report: CheckReport, *, demo: bool) -> int:
    if demo:
        return 2 if report.errors else 0
    if report.alerts:
        return 1
    if report.errors:
        return 2
    return 0
