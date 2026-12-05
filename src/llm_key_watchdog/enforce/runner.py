"""Decide and optionally perform kill-switch actions.

Live calls require all of these at once:

* ``enforce.enabled`` is true
* the CLI ``--enforce`` flag was passed
* ``enforce.live`` is true
* the target is on ``enforce.targets``
* the cooldown and hourly cap allow another live action

``--demo`` always stays on the dry-run path and never receives live clients.
A dry-run prints the exact call and the undo hint, and does not perform it.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

import httpx

from llm_key_watchdog.config import AppConfig, EnforceTarget, resolve_secret
from llm_key_watchdog.enforce import aws_actions
from llm_key_watchdog.errors import ProviderError
from llm_key_watchdog.http import send
from llm_key_watchdog.models import Alert, PlannedAction, severity_at_least, utc_stamp
from llm_key_watchdog.providers.anthropic import ANTHROPIC_VERSION
from llm_key_watchdog.providers.bedrock import _client_error_code, _is_aws_failure
from llm_key_watchdog.store import Store

OPENAI_ADMIN_KEYS = "https://platform.openai.com/settings/organization/admin-keys"
ANTHROPIC_KEYS = "https://platform.claude.com/keys/api-keys"
IAM_UNDO_DOCS = "https://docs.aws.amazon.com/IAM/latest/UserGuide/id-credentials-access-keys-update.html"

AwsFactory = Callable[[str, str], Any]


def enforce_mode(config: AppConfig, *, enforce_flag: bool, demo: bool) -> str:
    if demo:
        return "dry_run"
    if not enforce_flag or not config.enforce.enabled:
        return "off"
    if config.enforce.live:
        return "live"
    return "dry_run"


def plan_actions(
    config: AppConfig,
    store: Store,
    alerts: list[Alert],
    *,
    mode: str,
    now: datetime,
    http: httpx.Client | None = None,
    aws_factory: AwsFactory | None = None,
) -> list[PlannedAction]:
    if mode == "off":
        return []
    chosen = [
        alert
        for alert in alerts
        if alert.kind in config.enforce.kinds and severity_at_least(alert.severity, config.enforce.min_severity)
    ]
    actions: list[PlannedAction] = []
    seen: set[tuple[str, str, str]] = set()
    live_count = _live_count(store, now, config.enforce.cooldown_seconds)
    for alert in chosen:
        targets = [target for target in config.enforce.targets if _matches(alert, target)]
        if not targets:
            action = _skipped(alert, "not allowlisted")
            store.log_action(action, when=now)
            actions.append(action)
            continue
        for target in targets:
            for spec in _specs(config, alert, target):
                key = (spec.provider, spec.target, spec.action)
                if key in seen:
                    continue
                seen.add(key)
                planned = _apply(
                    config,
                    store,
                    spec,
                    mode=mode,
                    now=now,
                    live_count=live_count,
                    http=http,
                    aws_factory=aws_factory,
                )
                if planned.executed:
                    live_count += 1
                store.log_action(planned, when=now)
                actions.append(planned)
    return actions


def _matches(alert: Alert, target: EnforceTarget) -> bool:
    if target.provider != _provider_family(alert.provider):
        return False
    if target.project_id and target.project_id != alert.project_id:
        return False
    if alert.key_id:
        if target.provider == "aws":
            return target.access_key_id == alert.key_id
        return target.key_id == alert.key_id
    return target.when_key_unknown


def _provider_family(provider: str) -> str:
    if provider == "bedrock":
        return "aws"
    return provider


def _skipped(alert: Alert, reason: str) -> PlannedAction:
    hint = _link_for(alert.provider)
    return PlannedAction(
        provider=alert.provider,
        action="alert_only",
        target=_target_label(alert),
        call=hint,
        dry_run=True,
        executed=False,
        skipped_reason=reason,
        undo_hint=hint,
        detail=alert.message,
    )


def _target_label(alert: Alert) -> str:
    return f"project={alert.project_id or '-'} key={alert.key_id or '-'}"


class _Spec:
    def __init__(
        self,
        *,
        provider: str,
        action: str,
        target: str,
        call: str,
        undo_hint: str,
        detail: str,
        perform: Callable[[], None] | None,
    ) -> None:
        self.provider = provider
        self.action = action
        self.target = target
        self.call = call
        self.undo_hint = undo_hint
        self.detail = detail
        self.perform = perform


def _specs(config: AppConfig, alert: Alert, target: EnforceTarget) -> list[_Spec]:
    family = _provider_family(alert.provider)
    if family == "openai":
        return [_openai_spec(config, target)]
    if family == "anthropic":
        return [_anthropic_spec(config, target)]
    return _aws_specs(config, target)


def _openai_spec(config: AppConfig, target: EnforceTarget) -> _Spec:
    action = config.enforce.openai_action
    base = config.openai.base_url
    label = f"project={target.project_id} key={target.key_id}"
    if action == "alert_only" or not target.project_id or not target.key_id:
        return _Spec(
            provider="openai",
            action="alert_only",
            target=label,
            call=f"Open the dashboard and revoke the key. Admin keys: {OPENAI_ADMIN_KEYS}",
            undo_hint="No API call was made.",
            detail="OpenAI delete needs a project id and an API key id from the usage API.",
            perform=None,
        )
    if action == "archive_project":
        url = f"{base}/organization/projects/{target.project_id}/archive"
        return _Spec(
            provider="openai",
            action="archive_project",
            target=label,
            call=f"POST {url}",
            undo_hint=(
                "Archiving a project cannot be undone. OpenAI keeps the project for "
                "usage history and does not offer an unarchive call."
            ),
            detail="This archives the whole project, not one key.",
            perform=lambda: _request("POST", url, config, provider="openai"),
        )
    url = f"{base}/organization/projects/{target.project_id}/api_keys/{target.key_id}"
    return _Spec(
        provider="openai",
        action="delete_key",
        target=label,
        call=f"DELETE {url}",
        undo_hint=(
            f"Deletion is permanent. Create a replacement key in the OpenAI dashboard. Admin keys: {OPENAI_ADMIN_KEYS}"
        ),
        detail="Deletes that project API key, including a service-account key.",
        perform=lambda: _request("DELETE", url, config, provider="openai"),
    )


def _anthropic_spec(config: AppConfig, target: EnforceTarget) -> _Spec:
    action = config.enforce.anthropic_action
    label = f"key={target.key_id or '-'}"
    if action == "alert_only" or not target.key_id:
        return _Spec(
            provider="anthropic",
            action="alert_only",
            target=label,
            call=f"Disable or delete the key at {ANTHROPIC_KEYS}",
            undo_hint="No API call was made.",
            detail="Anthropic key updates need the api_key_id from the analytics API.",
            perform=None,
        )
    status = "archived" if action == "archive_key" else "inactive"
    url = f"{config.anthropic.base_url}/v1/organizations/api_keys/{target.key_id}"
    if status == "archived":
        undo = f"An archived key cannot be reactivated. Create a new key at {ANTHROPIC_KEYS}"
    else:
        undo = f'POST {url} with body {{"status": "active"}} to turn the key back on.'
    return _Spec(
        provider="anthropic",
        action="archive_key" if status == "archived" else "disable_key",
        target=label,
        call=f"POST {url} body status={status}",
        undo_hint=undo,
        detail="Uses the Admin API update-key endpoint.",
        perform=lambda: _request(
            "POST",
            url,
            config,
            provider="anthropic",
            json_body={"status": status},
        ),
    )


def _aws_specs(config: AppConfig, target: EnforceTarget) -> list[_Spec]:
    action = config.enforce.aws_action
    label = f"user={target.iam_user or '-'} access_key_id={target.access_key_id or '-'}"
    if action == "alert_only" or not target.iam_user or not target.access_key_id:
        return [
            _Spec(
                provider="aws",
                action="alert_only",
                target=label,
                call=(
                    "CloudWatch Bedrock metrics do not name an IAM principal. "
                    "Deactivate the access key in IAM yourself. " + IAM_UNDO_DOCS
                ),
                undo_hint="No API call was made.",
                detail="Set iam_user and access_key_id on an allowlist target.",
                perform=None,
            )
        ]
    specs: list[_Spec] = []
    if action in {"deactivate_access_key", "both"}:
        specs.append(
            _Spec(
                provider="aws",
                action="deactivate_access_key",
                target=label,
                call=aws_actions.deactivate_call(target.iam_user, target.access_key_id),
                undo_hint=aws_actions.deactivate_undo(target.iam_user, target.access_key_id),
                detail=("IAM authorization is eventually consistent and can take seconds or longer to apply."),
                perform=lambda: _aws_deactivate(config, target),
            )
        )
    if action in {"deny_bedrock", "both"}:
        specs.append(
            _Spec(
                provider="aws",
                action="deny_bedrock",
                target=label,
                call=aws_actions.deny_call(target.iam_user),
                undo_hint=aws_actions.deny_undo(target.iam_user),
                detail=(
                    "Inline deny for bedrock:InvokeModel, InvokeModelWithResponseStream, and CreateModelInvocationJob."
                ),
                perform=lambda: _aws_deny(config, target),
            )
        )
    return specs


def _apply(
    config: AppConfig,
    store: Store,
    spec: _Spec,
    *,
    mode: str,
    now: datetime,
    live_count: int,
    http: httpx.Client | None,
    aws_factory: AwsFactory | None,
) -> PlannedAction:
    del http, aws_factory  # execution closures capture config, not these
    blocked = _blocked(store, config, spec, now, live_count)
    dry_run = mode != "live" or spec.perform is None
    if spec.perform is None:
        return PlannedAction(
            provider=spec.provider,
            action=spec.action,
            target=spec.target,
            call=spec.call,
            dry_run=True,
            executed=False,
            skipped_reason="",
            undo_hint=spec.undo_hint,
            detail=spec.detail,
        )
    if blocked:
        return PlannedAction(
            provider=spec.provider,
            action=spec.action,
            target=spec.target,
            call=spec.call,
            dry_run=mode != "live",
            executed=False,
            skipped_reason=blocked,
            undo_hint=spec.undo_hint,
            detail=spec.detail,
        )
    if dry_run:
        return PlannedAction(
            provider=spec.provider,
            action=spec.action,
            target=spec.target,
            call=spec.call,
            dry_run=True,
            executed=False,
            skipped_reason="",
            undo_hint=spec.undo_hint,
            detail=spec.detail,
        )
    try:
        spec.perform()
    except ProviderError as exc:
        return PlannedAction(
            provider=spec.provider,
            action=spec.action,
            target=spec.target,
            call=spec.call,
            dry_run=False,
            executed=False,
            skipped_reason=str(exc),
            undo_hint=spec.undo_hint,
            detail=spec.detail,
        )
    return PlannedAction(
        provider=spec.provider,
        action=spec.action,
        target=spec.target,
        call=spec.call,
        dry_run=False,
        executed=True,
        skipped_reason="",
        undo_hint=spec.undo_hint,
        detail=spec.detail,
    )


def _blocked(store: Store, config: AppConfig, spec: _Spec, now: datetime, live_count: int) -> str:
    if live_count >= config.enforce.max_actions_per_hour:
        return f"rate limit {config.enforce.max_actions_per_hour} live actions per hour"
    since = utc_stamp(now - timedelta(seconds=config.enforce.cooldown_seconds))
    for provider, target, action, _created in store.recent_live_actions(since=since):
        if provider == spec.provider and target == spec.target and action == spec.action:
            return f"cooldown {config.enforce.cooldown_seconds}s"
    return ""


def _live_count(store: Store, now: datetime, cooldown_seconds: int) -> int:
    del cooldown_seconds
    since = utc_stamp(now - timedelta(hours=1))
    return len(store.recent_live_actions(since=since))


def _request(
    method: str,
    url: str,
    config: AppConfig,
    *,
    provider: str,
    json_body: dict[str, str] | None = None,
) -> None:
    if provider == "openai":
        key = resolve_secret(config.openai.admin_key, config.openai.admin_key_env)
        if not key:
            raise ProviderError(f"{config.openai.admin_key_env} is not set")
        headers = {"Authorization": f"Bearer {key}"}
    elif provider == "anthropic":
        key = resolve_secret(config.anthropic.admin_key, config.anthropic.admin_key_env)
        if not key:
            raise ProviderError(f"{config.anthropic.admin_key_env} is not set")
        headers = {
            "x-api-key": key,
            "anthropic-version": ANTHROPIC_VERSION,
            "content-type": "application/json",
        }
    else:
        raise ProviderError(f"no HTTP kill switch for {provider}")
    # A fresh client keeps tests able to inject via monkeypatch of httpx.Client
    # only when they want the real path. Callers pass nothing; tests patch
    # httpx.Client in the live tests by replacing _request's client factory.
    with _http_client() as client:
        response = send(
            client,
            method,
            url,
            provider=provider,
            label=method,
            headers=headers,
            json_body=json_body,
        )
    if response.status_code >= 300:
        raise ProviderError(f"{method} failed with HTTP {response.status_code}")


def _http_client() -> httpx.Client:
    from llm_key_watchdog.http import make_client

    return make_client()


_AWS_FACTORY: AwsFactory | None = None


def set_aws_factory(factory: AwsFactory | None) -> None:
    global _AWS_FACTORY
    _AWS_FACTORY = factory


def _aws_client() -> Any:
    if _AWS_FACTORY is not None:
        return _AWS_FACTORY("iam", "us-east-1")
    import boto3  # type: ignore[import-untyped]

    return boto3.client("iam", region_name="us-east-1")


def _aws_call(action: str, call: Callable[[], None]) -> None:
    try:
        call()
    except Exception as exc:
        if not _is_aws_failure(exc):
            raise
        if type(exc).__name__ == "ClientError" or "ClientError" in {cls.__name__ for cls in type(exc).__mro__}:
            raise ProviderError(f"IAM {action} returned {_client_error_code(exc)}") from exc
        raise ProviderError(f"IAM {action} failed ({type(exc).__name__})") from exc


def _aws_deactivate(config: AppConfig, target: EnforceTarget) -> None:
    del config

    def call() -> None:
        _aws_client().update_access_key(
            UserName=target.iam_user,
            AccessKeyId=target.access_key_id,
            Status="Inactive",
        )

    _aws_call("UpdateAccessKey", call)


def _aws_deny(config: AppConfig, target: EnforceTarget) -> None:
    del config
    _aws_call("PutUserPolicy", lambda: aws_actions.put_deny(_aws_client(), target.iam_user))


def _link_for(provider: str) -> str:
    if provider == "openai":
        return OPENAI_ADMIN_KEYS
    if provider == "anthropic":
        return ANTHROPIC_KEYS
    return IAM_UNDO_DOCS
