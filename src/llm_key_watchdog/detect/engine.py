"""Turn stored buckets into alerts.

The first check for a series seeds every closed bucket except the newest one,
then scores only that newest bucket. Later checks score each closed bucket
that was not stored yet. Open buckets (``bucket_end`` in the future) are not
stored and not scored, because the provider total for that bucket is still
incomplete.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from llm_key_watchdog.config import AppConfig, DetectConfig
from llm_key_watchdog.detect.baseline import score_ewma, score_median_mad
from llm_key_watchdog.models import Alert, UsageSample, series_key, utc_stamp
from llm_key_watchdog.store import Store

_KIND = {
    "total_tokens": "token_spike",
    "spend_usd": "spend_spike",
    "invocations": "invocation_spike",
}


@dataclass(frozen=True)
class _Point:
    sample: UsageSample
    metric: str
    value: float
    series: str
    stamp: str


def detect(
    config: AppConfig,
    store: Store,
    samples: list[UsageSample],
    now: datetime,
) -> list[Alert]:
    closed = [sample for sample in samples if sample.bucket_end <= now]
    points = _collapse(_points(closed))
    by_series: dict[str, list[_Point]] = {}
    for point in points:
        by_series.setdefault(point.series, []).append(point)

    scored: list[_Point] = []
    seeded_samples: list[UsageSample] = []
    for series, series_points in by_series.items():
        ordered = sorted(series_points, key=lambda item: item.stamp)
        prior = store.buckets(series)
        if not prior:
            seed = ordered[:-1]
            current = ordered[-1:]
        else:
            seed = []
            current = []
            for point in ordered:
                if point.stamp in prior:
                    store.upsert(series, point.stamp, point.value)
                else:
                    current.append(point)
        for point in seed:
            store.upsert(series, point.stamp, point.value)
            seeded_samples.append(point.sample)
        for point in current:
            scored.append(point)

    _remember_entities(store, seeded_samples)
    alerts: list[Alert] = []
    scored_samples: list[UsageSample] = []
    seen_scored: set[int] = set()
    for point in sorted(scored, key=lambda item: item.stamp):
        history = store.values_before(point.series, point.stamp)
        alerts.extend(_spike_alerts(config.detect, point, history))
        store.upsert(point.series, point.stamp, point.value)
        if id(point.sample) not in seen_scored:
            scored_samples.append(point.sample)
            seen_scored.add(id(point.sample))

    warm = _warm_providers(store, config, closed)
    alerts.extend(_first_seen(config, store, scored_samples, warm))
    alerts.extend(_off_hours(config, scored_samples))
    alerts.extend(_budgets(config, store, scored))
    return alerts


def _points(samples: list[UsageSample]) -> list[_Point]:
    points: list[_Point] = []
    for sample in samples:
        stamp = utc_stamp(sample.bucket_start)
        for metric, value in sample.metrics().items():
            points.append(
                _Point(
                    sample=sample,
                    metric=metric,
                    value=value,
                    series=series_key(
                        sample.provider,
                        sample.project_id,
                        sample.key_id,
                        sample.model,
                        sample.region,
                        metric,
                    ),
                    stamp=stamp,
                )
            )
    return points


def _collapse(points: list[_Point]) -> list[_Point]:
    merged: dict[tuple[str, str], _Point] = {}
    for point in points:
        key = (point.series, point.stamp)
        existing = merged.get(key)
        if existing is None:
            merged[key] = point
            continue
        merged[key] = _Point(
            sample=point.sample,
            metric=point.metric,
            value=existing.value + point.value,
            series=point.series,
            stamp=point.stamp,
        )
    return list(merged.values())


def _spike_alerts(detect: DetectConfig, point: _Point, history: list[float]) -> list[Alert]:
    floor = _floor(detect, point.metric)
    if detect.method == "ewma":
        scored = score_ewma(
            history,
            point.value,
            alpha=detect.ewma_alpha,
            min_points=detect.min_baseline_points,
            absolute_floor=floor,
        )
        threshold = detect.ewma_z_threshold
    else:
        scored = score_median_mad(
            history,
            point.value,
            min_points=detect.min_baseline_points,
            absolute_floor=floor,
        )
        threshold = detect.mad_z_threshold
    if scored is None or scored.score < threshold or point.value < floor:
        return []
    if point.value <= scored.center:
        return []
    severe = math.isinf(scored.score) or scored.score >= max(threshold * 2, 6)
    severity = "critical" if severe else "high"
    shown = "inf" if math.isinf(scored.score) else f"{scored.score:.2f}"
    score_text = f"z={shown}, flat baseline" if scored.flat_break else f"z={shown}"
    message = (
        f"{point.metric} {_fmt(point.value)} vs center {_fmt(scored.center)} "
        f"({scored.method} {score_text}, scale={_fmt(scored.scale)}, n={scored.points})"
    )
    sample = point.sample
    return [
        Alert(
            kind=_KIND[point.metric],
            severity=severity,
            provider=sample.provider,
            project_id=sample.project_id,
            key_id=sample.key_id,
            model=sample.model,
            region=sample.region,
            bucket_start=sample.bucket_start,
            metric=point.metric,
            value=point.value,
            baseline=scored.center,
            score=None if math.isinf(scored.score) else scored.score,
            message=message,
        )
    ]


def _fmt(value: float) -> str:
    if math.isfinite(value) and abs(value - round(value)) < 1e-6 and abs(value) < 1e15:
        return f"{value:,.0f}"
    return f"{value:.4g}"


def _floor(detect: DetectConfig, metric: str) -> float:
    if metric == "total_tokens":
        return detect.min_absolute_tokens
    if metric == "spend_usd":
        return detect.min_absolute_usd
    return detect.min_absolute_invocations


def _remember_entities(store: Store, samples: list[UsageSample]) -> None:
    for sample in samples:
        if sample.model and sample.kind != "cost":
            store.remember_seen(sample.provider, "model", sample.model, sample.bucket_start)
        if sample.region:
            store.remember_seen(sample.provider, "region", sample.region, sample.bucket_start)


def _warm_providers(store: Store, config: AppConfig, samples: list[UsageSample]) -> set[str]:
    needed = config.detect.first_seen_warmup_buckets
    providers = {sample.provider for sample in samples}
    if needed <= 0:
        return providers
    return {provider for provider in providers if store.count_distinct_buckets(provider) >= needed}


def _first_seen(
    config: AppConfig,
    store: Store,
    samples: list[UsageSample],
    warm: set[str],
) -> list[Alert]:
    alerts: list[Alert] = []
    for sample in samples:
        ready = sample.provider in warm
        unseen_model = (
            config.detect.first_seen_models
            and bool(sample.model)
            and sample.kind != "cost"
            and not store.seen(sample.provider, "model", sample.model)
        )
        if unseen_model:
            if ready:
                alerts.append(
                    _entity_alert(
                        sample,
                        kind="first_seen_model",
                        metric="model",
                        value_label=sample.model,
                    )
                )
            store.remember_seen(sample.provider, "model", sample.model, sample.bucket_start)
        unseen_region = (
            config.detect.first_seen_regions
            and bool(sample.region)
            and not store.seen(sample.provider, "region", sample.region)
        )
        if unseen_region:
            if ready:
                alerts.append(
                    _entity_alert(
                        sample,
                        kind="first_seen_region",
                        metric="region",
                        value_label=sample.region,
                    )
                )
            store.remember_seen(sample.provider, "region", sample.region, sample.bucket_start)
    return alerts


def _entity_alert(sample: UsageSample, *, kind: str, metric: str, value_label: str) -> Alert:
    return Alert(
        kind=kind,
        severity="medium",
        provider=sample.provider,
        project_id=sample.project_id,
        key_id=sample.key_id,
        model=sample.model,
        region=sample.region,
        bucket_start=sample.bucket_start,
        metric=metric,
        value=float(sample.total_tokens or 0),
        baseline=None,
        score=None,
        message=f"first seen {metric} {value_label} on {sample.provider}",
    )


def _off_hours(config: AppConfig, samples: list[UsageSample]) -> list[Alert]:
    rules = config.detect.off_hours
    if not rules.enabled:
        return []
    zone = ZoneInfo(rules.timezone)
    alerts: list[Alert] = []
    seen: set[tuple[str, str, str]] = set()
    for sample in samples:
        marker = (sample.provider, sample.key_id, utc_stamp(sample.bucket_start))
        if marker in seen:
            continue
        local = sample.bucket_start.astimezone(zone)
        in_hours = local.weekday() in rules.days and rules.start <= local.time() < rules.end
        if in_hours:
            continue
        tokens = float(sample.total_tokens or 0)
        usd = float(sample.cost_usd or 0.0)
        if tokens < rules.min_tokens and usd < rules.min_usd:
            continue
        seen.add(marker)
        alerts.append(
            Alert(
                kind="off_hours",
                severity="medium",
                provider=sample.provider,
                project_id=sample.project_id,
                key_id=sample.key_id,
                model=sample.model,
                region=sample.region,
                bucket_start=sample.bucket_start,
                metric="off_hours",
                value=tokens if tokens >= rules.min_tokens else usd,
                baseline=None,
                score=None,
                message=(
                    f"usage at {local.strftime('%Y-%m-%d %H:%M %Z')} "
                    f"is outside business hours {rules.start.strftime('%H:%M')}-"
                    f"{rules.end.strftime('%H:%M')} {rules.timezone}"
                ),
            )
        )
    return alerts


def _budgets(config: AppConfig, store: Store, scored: list[_Point]) -> list[Alert]:
    if not config.detect.budgets or not scored:
        return []
    zone = ZoneInfo(config.detect.off_hours.timezone)
    alerts: list[Alert] = []
    emitted: set[str] = set()
    for point in scored:
        sample = point.sample
        local = sample.bucket_start.astimezone(zone)
        for rule in config.detect.budgets:
            if rule.metric != point.metric:
                continue
            if rule.window == "day":
                start_local = local.replace(hour=0, minute=0, second=0, microsecond=0)
                end_local = start_local + timedelta(days=1)
            else:
                start_local = local.replace(minute=0, second=0, microsecond=0)
                end_local = start_local + timedelta(hours=1)
            marker = f"{sample.provider}|{sample.project_id}|{rule.metric}|{rule.window}|{start_local.isoformat()}"
            if marker in emitted:
                continue
            total = sum(
                store.values_between(
                    provider=sample.provider,
                    project_id=sample.project_id,
                    metric=rule.metric,
                    start=utc_stamp(start_local),
                    end=utc_stamp(end_local),
                )
            )
            if total < rule.amount:
                continue
            emitted.add(marker)
            severity = "critical" if rule.amount > 0 and total >= rule.amount * 2 else "high"
            alerts.append(
                Alert(
                    kind="budget",
                    severity=severity,
                    provider=sample.provider,
                    project_id=sample.project_id,
                    key_id=sample.key_id,
                    model=sample.model,
                    region=sample.region,
                    bucket_start=start_local,
                    metric=rule.metric,
                    value=total,
                    baseline=rule.amount,
                    score=None,
                    message=(
                        f"{rule.metric} {total:.4g} over {rule.window} starting "
                        f"{start_local.strftime('%Y-%m-%d %H:%M %Z')} exceeds {rule.amount:.4g}"
                    ),
                )
            )
    return alerts
