"""Project stored spend to the end of the current month. No network calls.

The pace window starts at the earliest stored ``spend_usd`` bucket in the
current month (in ``detect.off_hours.timezone``) and ends at ``now``. Days
with no stored row count as zero, so a short lookback understates the month.

```text
elapsed = now - first_bucket_start
remaining = month_end - now
projected = stored + stored * remaining / elapsed
```

``elapsed`` is measured per provider and project. A bucket before the local
month, or a token row, is not included.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from llm_key_watchdog.config import AppConfig
from llm_key_watchdog.models import utc_stamp
from llm_key_watchdog.store import Store


@dataclass(frozen=True)
class PaceRow:
    provider: str
    project_id: str
    stored_usd: float
    projected_usd: float


@dataclass(frozen=True)
class MonthForecast:
    timezone: str
    month: str
    now: datetime
    month_start: datetime
    month_end: datetime
    window_start: datetime | None
    rows: tuple[PaceRow, ...]
    day_budgets: tuple[float, ...]


def project_month(config: AppConfig, store: Store, *, now: datetime) -> MonthForecast:
    clock = now.astimezone(UTC) if now.tzinfo is not None else now.replace(tzinfo=UTC)
    zone = ZoneInfo(config.detect.off_hours.timezone)
    local = clock.astimezone(zone)
    month_start = local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    if month_start.month == 12:
        month_end = month_start.replace(year=month_start.year + 1, month=1)
    else:
        month_end = month_start.replace(month=month_start.month + 1)
    grouped: dict[tuple[str, str], list[tuple[datetime, float]]] = {}
    for series, stamp, value in store.metric_rows("spend_usd", start=utc_stamp(month_start), end=utc_stamp(clock)):
        parts = series.split("|")
        if len(parts) < 6 or parts[-1] != "spend_usd":
            continue
        when = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
        grouped.setdefault((parts[0], parts[1]), []).append((when, value))

    remaining = max(0.0, (month_end - clock).total_seconds())
    rows: list[PaceRow] = []
    window_start: datetime | None = None
    for provider, project in sorted(grouped):
        points = grouped[(provider, project)]
        stored = sum(value for _, value in points)
        first = min(when for when, _ in points)
        if window_start is None or first < window_start:
            window_start = first
        elapsed = (clock - first).total_seconds()
        projected = stored if elapsed <= 0 else stored + stored * remaining / elapsed
        rows.append(PaceRow(provider, project, stored, projected))
    day_budgets = tuple(
        rule.amount for rule in config.detect.budgets if rule.metric == "spend_usd" and rule.window == "day"
    )
    return MonthForecast(
        timezone=config.detect.off_hours.timezone,
        month=month_start.strftime("%Y-%m"),
        now=clock,
        month_start=month_start,
        month_end=month_end,
        window_start=window_start,
        rows=tuple(rows),
        day_budgets=day_budgets,
    )


def format_forecast(report: MonthForecast) -> str:
    lines = [
        f"forecast: {report.month} timezone={report.timezone}",
        f"through: {utc_stamp(report.now)}",
        f"month ends: {utc_stamp(report.month_end)}",
    ]
    if not report.rows or report.window_start is None:
        lines.append("No stored spend_usd in this month. Run check so closed cost buckets are saved.")
        lines.append("Linear run-rate of stored spend. Missing days count as zero. No provider was called.")
        return "\n".join(lines) + "\n"
    lines.append(f"pace window starts: {utc_stamp(report.window_start)}")
    lines.append("provider project stored_usd projected_month_end_usd")
    stored_total = 0.0
    projected_total = 0.0
    for row in report.rows:
        lines.append(f"{row.provider} {row.project_id or '-'} {row.stored_usd:.2f} {row.projected_usd:.2f}")
        stored_total += row.stored_usd
        projected_total += row.projected_usd
    lines.append(f"total - {stored_total:.2f} {projected_total:.2f}")
    days = (report.month_end - report.month_start).days
    for amount in report.day_budgets:
        extended = amount * days
        lines.append(
            f"day budget {amount:.2f} USD extended across {days} days is {extended:.2f} USD per provider and project"
        )
        for row in report.rows:
            if row.projected_usd > extended:
                label = f"{row.provider} {row.project_id or '-'}"
                lines.append(f"{label} projected month-end is above that extended day budget")
    lines.append("Linear run-rate of stored spend. Missing days count as zero. No provider was called.")
    return "\n".join(lines) + "\n"
