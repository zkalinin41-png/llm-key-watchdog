"""YAML config. Secrets are read from the environment or from a gitignored file."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import time
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml

from llm_key_watchdog.errors import ConfigError, io_reason

DEFAULT_IGNORE: tuple[str, ...] = (
    ".git/**",
    "node_modules/**",
    ".venv/**",
    "venv/**",
    "__pycache__/**",
    "dist/**",
    "build/**",
    ".mypy_cache/**",
    ".ruff_cache/**",
    ".pytest_cache/**",
    "tests/fixtures/**",
    "**/tests/fixtures/**",
    ".llm-key-watchdog/**",
    "**/*.png",
    "**/*.gif",
    "**/*.svg",
    "**/*.sqlite",
    "**/*.whl",
    "**/*.pyc",
)


@dataclass(frozen=True)
class HttpProviderConfig:
    enabled: bool
    bucket_width: str
    lookback_hours: int
    base_url: str
    admin_key_env: str
    admin_key: str


@dataclass(frozen=True)
class BedrockConfig:
    enabled: bool
    regions: tuple[str, ...]
    period_seconds: int
    lookback_hours: int
    cost_explorer: bool
    max_models: int


@dataclass(frozen=True)
class BudgetRule:
    metric: str
    window: str
    amount: float


@dataclass(frozen=True)
class OffHoursConfig:
    enabled: bool
    timezone: str
    start: time
    end: time
    days: tuple[int, ...]
    min_tokens: float
    min_usd: float


@dataclass(frozen=True)
class DetectConfig:
    method: str
    mad_z_threshold: float
    ewma_alpha: float
    ewma_z_threshold: float
    min_baseline_points: int
    min_absolute_tokens: float
    min_absolute_usd: float
    min_absolute_invocations: float
    off_hours: OffHoursConfig
    budgets: tuple[BudgetRule, ...]
    first_seen_models: bool
    first_seen_regions: bool
    first_seen_warmup_buckets: int


@dataclass(frozen=True)
class SlackConfig:
    enabled: bool
    webhook_url: str
    webhook_url_env: str


@dataclass(frozen=True)
class TelegramConfig:
    enabled: bool
    bot_token: str
    bot_token_env: str
    chat_id: str
    chat_id_env: str


@dataclass(frozen=True)
class WebhookConfig:
    enabled: bool
    url: str
    url_env: str


@dataclass(frozen=True)
class EmailConfig:
    enabled: bool
    host: str
    host_env: str
    port: int
    username: str
    username_env: str
    password: str
    password_env: str
    sender: str
    sender_env: str
    recipient: str
    recipient_env: str
    starttls: bool


@dataclass(frozen=True)
class EnforceTarget:
    provider: str
    project_id: str = ""
    key_id: str = ""
    iam_user: str = ""
    access_key_id: str = ""
    when_key_unknown: bool = False


@dataclass(frozen=True)
class EnforceConfig:
    enabled: bool
    live: bool
    cooldown_seconds: int
    max_actions_per_hour: int
    openai_action: str
    anthropic_action: str
    aws_action: str
    min_severity: str
    kinds: tuple[str, ...]
    targets: tuple[EnforceTarget, ...]


@dataclass(frozen=True)
class ScanConfig:
    ignore: tuple[str, ...]
    min_entropy: float
    git_history_max_commits: int
    max_file_bytes: int


@dataclass(frozen=True)
class AppConfig:
    state_path: str
    watch_interval_seconds: int
    openai: HttpProviderConfig
    anthropic: HttpProviderConfig
    bedrock: BedrockConfig
    detect: DetectConfig
    slack: SlackConfig
    telegram: TelegramConfig
    webhook: WebhookConfig
    email: EmailConfig
    enforce: EnforceConfig
    scan: ScanConfig


def resolve_secret(explicit: str, env_name: str) -> str:
    if explicit.strip():
        return explicit.strip()
    if not env_name:
        return ""
    return os.environ.get(env_name, "").strip()


def default_config() -> AppConfig:
    return AppConfig(
        state_path=".llm-key-watchdog/state.sqlite",
        watch_interval_seconds=300,
        openai=HttpProviderConfig(
            enabled=False,
            bucket_width="1h",
            lookback_hours=72,
            base_url="https://api.openai.com/v1",
            admin_key_env="OPENAI_ADMIN_KEY",
            admin_key="",
        ),
        anthropic=HttpProviderConfig(
            enabled=False,
            bucket_width="1h",
            lookback_hours=72,
            base_url="https://api.anthropic.com",
            admin_key_env="ANTHROPIC_ADMIN_KEY",
            admin_key="",
        ),
        bedrock=BedrockConfig(
            enabled=False,
            regions=("us-east-1",),
            period_seconds=300,
            lookback_hours=24,
            cost_explorer=False,
            max_models=50,
        ),
        detect=DetectConfig(
            method="median_mad",
            mad_z_threshold=3.5,
            ewma_alpha=0.3,
            ewma_z_threshold=3.0,
            min_baseline_points=8,
            min_absolute_tokens=10_000,
            min_absolute_usd=1.0,
            min_absolute_invocations=100,
            off_hours=OffHoursConfig(
                enabled=True,
                timezone="UTC",
                start=time(9, 0),
                end=time(18, 0),
                days=(0, 1, 2, 3, 4),
                min_tokens=10_000,
                min_usd=1.0,
            ),
            budgets=(),
            first_seen_models=True,
            first_seen_regions=True,
            first_seen_warmup_buckets=24,
        ),
        slack=SlackConfig(enabled=False, webhook_url="", webhook_url_env="SLACK_WEBHOOK_URL"),
        telegram=TelegramConfig(
            enabled=False,
            bot_token="",
            bot_token_env="TELEGRAM_BOT_TOKEN",
            chat_id="",
            chat_id_env="TELEGRAM_CHAT_ID",
        ),
        webhook=WebhookConfig(enabled=False, url="", url_env="WEBHOOK_URL"),
        email=EmailConfig(
            enabled=False,
            host="",
            host_env="SMTP_HOST",
            port=587,
            username="",
            username_env="SMTP_USER",
            password="",
            password_env="SMTP_PASSWORD",
            sender="",
            sender_env="SMTP_FROM",
            recipient="",
            recipient_env="ALERT_EMAIL_TO",
            starttls=True,
        ),
        enforce=EnforceConfig(
            enabled=False,
            live=False,
            cooldown_seconds=3600,
            max_actions_per_hour=3,
            openai_action="delete_key",
            anthropic_action="disable_key",
            aws_action="deactivate_access_key",
            min_severity="high",
            kinds=("token_spike", "spend_spike", "budget"),
            targets=(),
        ),
        scan=ScanConfig(
            ignore=DEFAULT_IGNORE,
            min_entropy=3.0,
            git_history_max_commits=200,
            max_file_bytes=1_000_000,
        ),
    )


def resolve_config_path(path: str | None) -> str | None:
    """Return the config path check would read, or None when the defaults apply."""

    if path is not None:
        return path
    env_path = os.environ.get("WATCHDOG_CONFIG", "").strip()
    if env_path:
        return env_path
    if Path("watchdog.yaml").is_file():
        return "watchdog.yaml"
    return None


def load_config(path: str | None) -> AppConfig:
    path = resolve_config_path(path)
    if path is None:
        return default_config()
    file_path = Path(path)
    if not file_path.is_file():
        raise ConfigError(f"config file not found: {path}")
    try:
        text = file_path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise ConfigError(f"{path}: file is not valid UTF-8 at byte {exc.start}") from exc
    except OSError as exc:
        raise ConfigError(f"cannot read config file {path}: {io_reason(exc)}") from exc
    try:
        loaded = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigError(_yaml_error(path, exc)) from exc
    if loaded is None:
        return default_config()
    if not isinstance(loaded, dict):
        raise ConfigError("config root must be a mapping")
    return _merge(loaded)


def describe_config(config: AppConfig, source: str) -> str:
    """Human summary. Secret values are reported as set or missing, never printed."""

    budgets = (
        ", ".join(f"{item.metric}/{item.window}={item.amount:g}" for item in config.detect.budgets)
        if config.detect.budgets
        else "none"
    )
    lines = [
        f"config: {source}",
        f"state_path: {config.state_path}",
        f"watch_interval_seconds: {config.watch_interval_seconds}",
        "providers:",
        (
            f"  openai: enabled={_flag(config.openai.enabled)} "
            f"bucket={config.openai.bucket_width} "
            f"key={_secret(config.openai.admin_key, config.openai.admin_key_env)}"
        ),
        (
            f"  anthropic: enabled={_flag(config.anthropic.enabled)} "
            f"bucket={config.anthropic.bucket_width} "
            f"key={_secret(config.anthropic.admin_key, config.anthropic.admin_key_env)}"
        ),
        (
            f"  bedrock: enabled={_flag(config.bedrock.enabled)} "
            f"regions={','.join(config.bedrock.regions)} "
            f"cost_explorer={_flag(config.bedrock.cost_explorer)}"
        ),
        (f"detect: method={config.detect.method} timezone={config.detect.off_hours.timezone} budgets={budgets}"),
        "notify:",
        (
            f"  slack: enabled={_flag(config.slack.enabled)} "
            f"url={_secret(config.slack.webhook_url, config.slack.webhook_url_env)}"
        ),
        (
            f"  telegram: enabled={_flag(config.telegram.enabled)} "
            f"token={_secret(config.telegram.bot_token, config.telegram.bot_token_env)} "
            f"chat={_secret(config.telegram.chat_id, config.telegram.chat_id_env)}"
        ),
        (
            f"  webhook: enabled={_flag(config.webhook.enabled)} "
            f"url={_secret(config.webhook.url, config.webhook.url_env)}"
        ),
        (f"  email: enabled={_flag(config.email.enabled)} host={_secret(config.email.host, config.email.host_env)}"),
        "enforce:",
        (
            f"  enabled={_flag(config.enforce.enabled)} "
            f"live={_flag(config.enforce.live)} "
            f"targets={len(config.enforce.targets)}"
        ),
        (
            f"  actions: openai={config.enforce.openai_action} "
            f"anthropic={config.enforce.anthropic_action} "
            f"aws={config.enforce.aws_action}"
        ),
        (
            f"scan: min_entropy={config.scan.min_entropy:g} "
            f"max_file_bytes={config.scan.max_file_bytes} "
            f"git_history_max_commits={config.scan.git_history_max_commits}"
        ),
    ]
    return "\n".join(lines) + "\n"


def _flag(value: bool) -> str:
    return "true" if value else "false"


def _secret(explicit: str, env_name: str) -> str:
    return "set" if resolve_secret(explicit, env_name) else "missing"


def _yaml_error(path: str, exc: yaml.YAMLError) -> str:
    problem = getattr(exc, "problem", None)
    detail = problem if isinstance(problem, str) and problem else "invalid YAML"
    mark = getattr(exc, "problem_mark", None)
    line = getattr(mark, "line", None)
    column = getattr(mark, "column", None)
    if isinstance(line, int) and isinstance(column, int):
        return f"invalid YAML in {path}:{line + 1}:{column + 1}: {detail}"
    return f"invalid YAML in {path}: {detail}"


def _merge(raw: Mapping[str, Any]) -> AppConfig:
    base = default_config()
    known = {
        "state_path",
        "watch_interval_seconds",
        "providers",
        "detect",
        "notify",
        "enforce",
        "scan",
    }
    _reject_unknown(raw, known, "config")
    providers = _mapping(raw.get("providers", {}), "providers")
    notify = _mapping(raw.get("notify", {}), "notify")
    return AppConfig(
        state_path=_str(raw, "state_path", base.state_path),
        watch_interval_seconds=_int(raw, "watch_interval_seconds", base.watch_interval_seconds),
        openai=_http_provider(
            providers,
            "openai",
            base.openai,
            widths=("1m", "1h", "1d"),
        ),
        anthropic=_http_provider(
            providers,
            "anthropic",
            base.anthropic,
            widths=("1m", "1h", "1d"),
        ),
        bedrock=_bedrock(providers, base.bedrock),
        detect=_detect(_mapping(raw.get("detect", {}), "detect"), base.detect),
        slack=_slack(_mapping(notify.get("slack", {}), "notify.slack"), base.slack),
        telegram=_telegram(
            _mapping(notify.get("telegram", {}), "notify.telegram"),
            base.telegram,
        ),
        webhook=_webhook(_mapping(notify.get("webhook", {}), "notify.webhook"), base.webhook),
        email=_email(_mapping(notify.get("email", {}), "notify.email"), base.email),
        enforce=_enforce(_mapping(raw.get("enforce", {}), "enforce"), base.enforce),
        scan=_scan(_mapping(raw.get("scan", {}), "scan"), base.scan),
    )


def _http_provider(
    providers: Mapping[str, Any],
    name: str,
    base: HttpProviderConfig,
    *,
    widths: tuple[str, ...],
) -> HttpProviderConfig:
    raw = _mapping(providers.get(name, {}), f"providers.{name}")
    _reject_unknown(
        raw,
        {"enabled", "bucket_width", "lookback_hours", "base_url", "admin_key_env", "admin_key"},
        f"providers.{name}",
    )
    width = _str(raw, "bucket_width", base.bucket_width)
    if width not in widths:
        raise ConfigError(f"providers.{name}.bucket_width must be one of {', '.join(widths)}")
    return HttpProviderConfig(
        enabled=_bool(raw, "enabled", base.enabled),
        bucket_width=width,
        lookback_hours=_positive_int(raw, "lookback_hours", base.lookback_hours, f"providers.{name}"),
        base_url=_str(raw, "base_url", base.base_url).rstrip("/"),
        admin_key_env=_str(raw, "admin_key_env", base.admin_key_env),
        admin_key=_str(raw, "admin_key", base.admin_key),
    )


def _bedrock(providers: Mapping[str, Any], base: BedrockConfig) -> BedrockConfig:
    raw = _mapping(providers.get("bedrock", {}), "providers.bedrock")
    _reject_unknown(
        raw,
        {"enabled", "regions", "period_seconds", "lookback_hours", "cost_explorer", "max_models"},
        "providers.bedrock",
    )
    regions = raw.get("regions", list(base.regions))
    if not isinstance(regions, list) or not all(isinstance(item, str) and item for item in regions):
        raise ConfigError("providers.bedrock.regions must be a list of region names")
    period = _positive_int(raw, "period_seconds", base.period_seconds, "providers.bedrock")
    if period % 60 != 0:
        raise ConfigError("providers.bedrock.period_seconds must be a multiple of 60")
    return BedrockConfig(
        enabled=_bool(raw, "enabled", base.enabled),
        regions=tuple(regions),
        period_seconds=period,
        lookback_hours=_positive_int(raw, "lookback_hours", base.lookback_hours, "providers.bedrock"),
        cost_explorer=_bool(raw, "cost_explorer", base.cost_explorer),
        max_models=_positive_int(raw, "max_models", base.max_models, "providers.bedrock"),
    )


def _detect(raw: Mapping[str, Any], base: DetectConfig) -> DetectConfig:
    _reject_unknown(
        raw,
        {
            "method",
            "mad_z_threshold",
            "ewma_alpha",
            "ewma_z_threshold",
            "min_baseline_points",
            "min_absolute_tokens",
            "min_absolute_usd",
            "min_absolute_invocations",
            "off_hours",
            "budgets",
            "first_seen_models",
            "first_seen_regions",
            "first_seen_warmup_buckets",
        },
        "detect",
    )
    method = _str(raw, "method", base.method)
    if method not in {"median_mad", "ewma"}:
        raise ConfigError("detect.method must be median_mad or ewma")
    alpha = _float(raw, "ewma_alpha", base.ewma_alpha)
    if not 0 < alpha < 1:
        raise ConfigError("detect.ewma_alpha must be between 0 and 1")
    budgets_raw = raw.get("budgets", [])
    if not isinstance(budgets_raw, list):
        raise ConfigError("detect.budgets must be a list")
    budgets = tuple(_budget(item, index) for index, item in enumerate(budgets_raw))
    off_raw = _mapping(raw.get("off_hours", {}), "detect.off_hours")
    return DetectConfig(
        method=method,
        mad_z_threshold=_float(raw, "mad_z_threshold", base.mad_z_threshold),
        ewma_alpha=alpha,
        ewma_z_threshold=_float(raw, "ewma_z_threshold", base.ewma_z_threshold),
        min_baseline_points=_positive_int(raw, "min_baseline_points", base.min_baseline_points, "detect"),
        min_absolute_tokens=_float(raw, "min_absolute_tokens", base.min_absolute_tokens),
        min_absolute_usd=_float(raw, "min_absolute_usd", base.min_absolute_usd),
        min_absolute_invocations=_float(raw, "min_absolute_invocations", base.min_absolute_invocations),
        off_hours=_off_hours(off_raw, base.off_hours),
        budgets=budgets,
        first_seen_models=_bool(raw, "first_seen_models", base.first_seen_models),
        first_seen_regions=_bool(raw, "first_seen_regions", base.first_seen_regions),
        first_seen_warmup_buckets=max(
            0,
            _int(raw, "first_seen_warmup_buckets", base.first_seen_warmup_buckets),
        ),
    )


def _off_hours(raw: Mapping[str, Any], base: OffHoursConfig) -> OffHoursConfig:
    _reject_unknown(
        raw,
        {"enabled", "timezone", "start", "end", "days", "min_tokens", "min_usd"},
        "detect.off_hours",
    )
    timezone_name = _str(raw, "timezone", base.timezone)
    try:
        ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError as exc:
        raise ConfigError(f"detect.off_hours.timezone is unknown: {timezone_name}") from exc
    start = _hhmm(_str(raw, "start", base.start.strftime("%H:%M")), "detect.off_hours.start")
    end = _hhmm(_str(raw, "end", base.end.strftime("%H:%M")), "detect.off_hours.end")
    if start >= end:
        raise ConfigError("detect.off_hours start must be earlier than end on the same day")
    days_raw = raw.get("days", list(base.days))
    if not isinstance(days_raw, list) or not all(isinstance(item, int) for item in days_raw):
        raise ConfigError("detect.off_hours.days must be a list of integers 0-6 (Monday is 0)")
    if any(item < 0 or item > 6 for item in days_raw):
        raise ConfigError("detect.off_hours.days must be in 0..6")
    return OffHoursConfig(
        enabled=_bool(raw, "enabled", base.enabled),
        timezone=timezone_name,
        start=start,
        end=end,
        days=tuple(days_raw),
        min_tokens=_float(raw, "min_tokens", base.min_tokens),
        min_usd=_float(raw, "min_usd", base.min_usd),
    )


def _budget(item: object, index: int) -> BudgetRule:
    raw = _mapping(item, f"detect.budgets[{index}]")
    _reject_unknown(raw, {"metric", "window", "amount"}, f"detect.budgets[{index}]")
    metric = _str(raw, "metric", "")
    window = _str(raw, "window", "")
    if metric not in {"total_tokens", "spend_usd", "invocations"}:
        raise ConfigError(f"detect.budgets[{index}].metric is not supported")
    if window not in {"hour", "day"}:
        raise ConfigError(f"detect.budgets[{index}].window must be hour or day")
    amount = _float(raw, "amount", -1)
    if amount < 0:
        raise ConfigError(f"detect.budgets[{index}].amount must be >= 0")
    return BudgetRule(metric=metric, window=window, amount=amount)


def _slack(raw: Mapping[str, Any], base: SlackConfig) -> SlackConfig:
    _reject_unknown(raw, {"enabled", "webhook_url", "webhook_url_env"}, "notify.slack")
    return SlackConfig(
        enabled=_bool(raw, "enabled", base.enabled),
        webhook_url=_str(raw, "webhook_url", base.webhook_url),
        webhook_url_env=_str(raw, "webhook_url_env", base.webhook_url_env),
    )


def _telegram(raw: Mapping[str, Any], base: TelegramConfig) -> TelegramConfig:
    _reject_unknown(
        raw,
        {"enabled", "bot_token", "bot_token_env", "chat_id", "chat_id_env"},
        "notify.telegram",
    )
    return TelegramConfig(
        enabled=_bool(raw, "enabled", base.enabled),
        bot_token=_str(raw, "bot_token", base.bot_token),
        bot_token_env=_str(raw, "bot_token_env", base.bot_token_env),
        chat_id=_str(raw, "chat_id", base.chat_id),
        chat_id_env=_str(raw, "chat_id_env", base.chat_id_env),
    )


def _webhook(raw: Mapping[str, Any], base: WebhookConfig) -> WebhookConfig:
    _reject_unknown(raw, {"enabled", "url", "url_env"}, "notify.webhook")
    return WebhookConfig(
        enabled=_bool(raw, "enabled", base.enabled),
        url=_str(raw, "url", base.url),
        url_env=_str(raw, "url_env", base.url_env),
    )


def _email(raw: Mapping[str, Any], base: EmailConfig) -> EmailConfig:
    _reject_unknown(
        raw,
        {
            "enabled",
            "host",
            "host_env",
            "port",
            "username",
            "username_env",
            "password",
            "password_env",
            "sender",
            "sender_env",
            "recipient",
            "recipient_env",
            "starttls",
        },
        "notify.email",
    )
    return EmailConfig(
        enabled=_bool(raw, "enabled", base.enabled),
        host=_str(raw, "host", base.host),
        host_env=_str(raw, "host_env", base.host_env),
        port=_int(raw, "port", base.port),
        username=_str(raw, "username", base.username),
        username_env=_str(raw, "username_env", base.username_env),
        password=_str(raw, "password", base.password),
        password_env=_str(raw, "password_env", base.password_env),
        sender=_str(raw, "sender", base.sender),
        sender_env=_str(raw, "sender_env", base.sender_env),
        recipient=_str(raw, "recipient", base.recipient),
        recipient_env=_str(raw, "recipient_env", base.recipient_env),
        starttls=_bool(raw, "starttls", base.starttls),
    )


def _enforce(raw: Mapping[str, Any], base: EnforceConfig) -> EnforceConfig:
    _reject_unknown(
        raw,
        {
            "enabled",
            "live",
            "cooldown_seconds",
            "max_actions_per_hour",
            "openai_action",
            "anthropic_action",
            "aws_action",
            "min_severity",
            "kinds",
            "targets",
        },
        "enforce",
    )
    openai_action = _choice(
        raw,
        "openai_action",
        base.openai_action,
        {"delete_key", "archive_project", "alert_only"},
        "enforce",
    )
    anthropic_action = _choice(
        raw,
        "anthropic_action",
        base.anthropic_action,
        {"disable_key", "archive_key", "alert_only"},
        "enforce",
    )
    aws_action = _choice(
        raw,
        "aws_action",
        base.aws_action,
        {"deactivate_access_key", "deny_bedrock", "both", "alert_only"},
        "enforce",
    )
    severity = _choice(
        raw,
        "min_severity",
        base.min_severity,
        {"medium", "high", "critical"},
        "enforce",
    )
    kinds_raw = raw.get("kinds", list(base.kinds))
    if not isinstance(kinds_raw, list) or not all(isinstance(item, str) for item in kinds_raw):
        raise ConfigError("enforce.kinds must be a list of strings")
    targets_raw = raw.get("targets", [])
    if not isinstance(targets_raw, list):
        raise ConfigError("enforce.targets must be a list")
    return EnforceConfig(
        enabled=_bool(raw, "enabled", base.enabled),
        live=_bool(raw, "live", base.live),
        cooldown_seconds=_int(raw, "cooldown_seconds", base.cooldown_seconds),
        max_actions_per_hour=_positive_int(raw, "max_actions_per_hour", base.max_actions_per_hour, "enforce"),
        openai_action=openai_action,
        anthropic_action=anthropic_action,
        aws_action=aws_action,
        min_severity=severity,
        kinds=tuple(kinds_raw),
        targets=tuple(_target(item, index) for index, item in enumerate(targets_raw)),
    )


def _target(item: object, index: int) -> EnforceTarget:
    raw = _mapping(item, f"enforce.targets[{index}]")
    _reject_unknown(
        raw,
        {"provider", "project_id", "key_id", "iam_user", "access_key_id", "when_key_unknown"},
        f"enforce.targets[{index}]",
    )
    provider = _str(raw, "provider", "")
    if provider not in {"openai", "anthropic", "aws"}:
        raise ConfigError(f"enforce.targets[{index}].provider must be openai, anthropic, or aws")
    return EnforceTarget(
        provider=provider,
        project_id=_str(raw, "project_id", ""),
        key_id=_str(raw, "key_id", ""),
        iam_user=_str(raw, "iam_user", ""),
        access_key_id=_str(raw, "access_key_id", ""),
        when_key_unknown=_bool(raw, "when_key_unknown", False),
    )


def _scan(raw: Mapping[str, Any], base: ScanConfig) -> ScanConfig:
    _reject_unknown(
        raw,
        {"ignore", "min_entropy", "git_history_max_commits", "max_file_bytes"},
        "scan",
    )
    ignore_raw = raw.get("ignore", list(base.ignore))
    if not isinstance(ignore_raw, list) or not all(isinstance(item, str) for item in ignore_raw):
        raise ConfigError("scan.ignore must be a list of strings")
    return ScanConfig(
        ignore=tuple(ignore_raw),
        min_entropy=_float(raw, "min_entropy", base.min_entropy),
        git_history_max_commits=_positive_int(raw, "git_history_max_commits", base.git_history_max_commits, "scan"),
        max_file_bytes=_positive_int(raw, "max_file_bytes", base.max_file_bytes, "scan"),
    )


def _reject_unknown(raw: Mapping[str, Any], known: set[str], where: str) -> None:
    extra = sorted(set(raw) - known)
    if extra:
        raise ConfigError(f"unknown {where} field: {extra[0]}")


def _mapping(value: object, where: str) -> Mapping[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ConfigError(f"{where} must be a mapping")
    return value


def _str(raw: Mapping[str, Any], key: str, default: str) -> str:
    if key not in raw:
        return default
    value = raw[key]
    if not isinstance(value, str):
        raise ConfigError(f"{key} must be a string")
    return value


def _bool(raw: Mapping[str, Any], key: str, default: bool) -> bool:
    if key not in raw:
        return default
    value = raw[key]
    if not isinstance(value, bool):
        raise ConfigError(f"{key} must be true or false")
    return value


def _int(raw: Mapping[str, Any], key: str, default: int) -> int:
    if key not in raw:
        return default
    value = raw[key]
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{key} must be an integer")
    return value


def _positive_int(raw: Mapping[str, Any], key: str, default: int, where: str) -> int:
    value = _int(raw, key, default)
    if value <= 0:
        raise ConfigError(f"{where}.{key} must be a positive integer")
    return value


def _float(raw: Mapping[str, Any], key: str, default: float) -> float:
    if key not in raw:
        return default
    value = raw[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"{key} must be a number")
    return float(value)


def _choice(
    raw: Mapping[str, Any],
    key: str,
    default: str,
    allowed: set[str],
    where: str,
) -> str:
    value = _str(raw, key, default)
    if value not in allowed:
        raise ConfigError(f"{where}.{key} must be one of {', '.join(sorted(allowed))}")
    return value


def _hhmm(value: str, where: str) -> time:
    parts = value.split(":")
    if len(parts) != 2:
        raise ConfigError(f"{where} must be HH:MM")
    try:
        hour = int(parts[0])
        minute = int(parts[1])
    except ValueError as exc:
        raise ConfigError(f"{where} must be HH:MM") from exc
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ConfigError(f"{where} must be HH:MM")
    return time(hour, minute)
