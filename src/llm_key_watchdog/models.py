"""Shared records passed between providers, the detector, and the kill switch."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime

SEVERITY_RANK: dict[str, int] = {"medium": 1, "high": 2, "critical": 3}


def severity_at_least(level: str, minimum: str) -> bool:
    return SEVERITY_RANK[level] >= SEVERITY_RANK[minimum]


def utc_stamp(value: datetime) -> str:
    """Format UTC so string order matches time order."""

    aware = value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    return aware.strftime("%Y-%m-%dT%H:%M:%SZ")


def series_key(
    provider: str,
    project_id: str,
    key_id: str,
    model: str,
    region: str,
    metric: str,
) -> str:
    return "|".join((provider, project_id, key_id, model, region, metric))


@dataclass(frozen=True)
class UsageSample:
    """One closed time bucket from a provider.

    ``total_tokens`` and ``cost_usd`` are optional so a cost-only row does not
    insert a zero into the token baseline, and a token-only row does not insert
    a zero into the spend baseline.
    """

    provider: str
    bucket_start: datetime
    bucket_end: datetime
    kind: str
    project_id: str = ""
    key_id: str = ""
    model: str = ""
    region: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int | None = None
    requests: int = 0
    cost_usd: float | None = None
    invocations: int | None = None

    def metrics(self) -> dict[str, float]:
        values: dict[str, float] = {}
        if self.total_tokens is not None:
            values["total_tokens"] = float(self.total_tokens)
        if self.cost_usd is not None:
            values["spend_usd"] = self.cost_usd
        if self.invocations is not None:
            values["invocations"] = float(self.invocations)
        return values


@dataclass(frozen=True)
class Alert:
    kind: str
    severity: str
    provider: str
    project_id: str
    key_id: str
    model: str
    region: str
    bucket_start: datetime
    metric: str
    value: float
    baseline: float | None
    score: float | None
    message: str

    def fingerprint(self) -> str:
        return "|".join(
            (
                self.kind,
                self.provider,
                self.project_id,
                self.key_id,
                self.model,
                self.region,
                utc_stamp(self.bucket_start),
                self.metric,
            )
        )


@dataclass(frozen=True)
class PlannedAction:
    provider: str
    action: str
    target: str
    call: str
    dry_run: bool
    executed: bool
    skipped_reason: str
    undo_hint: str
    detail: str


@dataclass
class FetchResult:
    samples: list[UsageSample] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


@dataclass
class CheckReport:
    synthetic: bool
    alerts: list[Alert] = field(default_factory=list)
    actions: list[PlannedAction] = field(default_factory=list)
    providers: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    sample_count: int = 0
    enforce_mode: str = "off"
