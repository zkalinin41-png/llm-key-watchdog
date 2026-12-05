"""Slack, Telegram, generic webhook, and SMTP notifiers."""

from __future__ import annotations

import smtplib
from collections.abc import Callable, Mapping
from email.message import EmailMessage
from typing import Protocol

import httpx

from llm_key_watchdog.config import AppConfig, resolve_secret
from llm_key_watchdog.models import Alert, utc_stamp


class Notifier(Protocol):
    name: str

    def send(self, alerts: list[Alert]) -> None:
        """Deliver alerts. Raise on failure. Do not include secrets in the error."""


class SlackNotifier:
    name = "slack"

    def __init__(self, webhook_url: str, client: httpx.Client) -> None:
        self._url = webhook_url
        self._client = client

    def send(self, alerts: list[Alert]) -> None:
        _post(self._client, self._url, {"text": format_alerts(alerts)[:3500]}, label="Slack webhook")


class TelegramNotifier:
    name = "telegram"

    def __init__(self, token: str, chat_id: str, client: httpx.Client) -> None:
        self._token = token
        self._chat_id = chat_id
        self._client = client

    def send(self, alerts: list[Alert]) -> None:
        _post(
            self._client,
            f"https://api.telegram.org/bot{self._token}/sendMessage",
            {"chat_id": self._chat_id, "text": format_alerts(alerts)[:4000]},
            label="Telegram sendMessage",
        )


class WebhookNotifier:
    name = "webhook"

    def __init__(self, url: str, client: httpx.Client) -> None:
        self._url = url
        self._client = client

    def send(self, alerts: list[Alert]) -> None:
        _post(self._client, self._url, payload(alerts), label="webhook")


class EmailNotifier:
    name = "email"

    def __init__(
        self,
        *,
        host: str,
        port: int,
        username: str,
        password: str,
        sender: str,
        recipient: str,
        starttls: bool,
        smtp_factory: Callable[[str, int], SmtpClient] | None = None,
    ) -> None:
        self._host = host
        self._port = port
        self._username = username
        self._password = password
        self._sender = sender
        self._recipient = recipient
        self._starttls = starttls
        self._factory = smtp_factory or _default_smtp

    def send(self, alerts: list[Alert]) -> None:
        message = EmailMessage()
        message["Subject"] = f"llm-key-watchdog: {len(alerts)} alert(s)"
        message["From"] = self._sender
        message["To"] = self._recipient
        message.set_content(format_alerts(alerts))
        try:
            smtp = self._factory(self._host, self._port)
            if self._starttls:
                smtp.starttls()
            if self._username:
                smtp.login(self._username, self._password)
            smtp.send_message(message)
            smtp.quit()
        except OSError as exc:
            raise RuntimeError(f"SMTP delivery failed ({exc.__class__.__name__})") from exc


class SmtpClient(Protocol):
    def starttls(self) -> object: ...

    def login(self, user: str, password: str) -> object: ...

    def send_message(self, message: EmailMessage) -> object: ...

    def quit(self) -> object: ...


def _default_smtp(host: str, port: int) -> SmtpClient:
    return smtplib.SMTP(host, port, timeout=30)


def build_notifiers(
    config: AppConfig,
    client: httpx.Client,
    *,
    smtp_factory: Callable[[str, int], SmtpClient] | None = None,
) -> list[Notifier]:
    notifiers: list[Notifier] = []
    if config.slack.enabled:
        url = resolve_secret(config.slack.webhook_url, config.slack.webhook_url_env)
        if url:
            notifiers.append(SlackNotifier(url, client))
    if config.telegram.enabled:
        token = resolve_secret(config.telegram.bot_token, config.telegram.bot_token_env)
        chat = resolve_secret(config.telegram.chat_id, config.telegram.chat_id_env)
        if token and chat:
            notifiers.append(TelegramNotifier(token, chat, client))
    if config.webhook.enabled:
        url = resolve_secret(config.webhook.url, config.webhook.url_env)
        if url:
            notifiers.append(WebhookNotifier(url, client))
    if config.email.enabled:
        host = resolve_secret(config.email.host, config.email.host_env)
        sender = resolve_secret(config.email.sender, config.email.sender_env)
        recipient = resolve_secret(config.email.recipient, config.email.recipient_env)
        if host and sender and recipient:
            notifiers.append(
                EmailNotifier(
                    host=host,
                    port=config.email.port,
                    username=resolve_secret(config.email.username, config.email.username_env),
                    password=resolve_secret(config.email.password, config.email.password_env),
                    sender=sender,
                    recipient=recipient,
                    starttls=config.email.starttls,
                    smtp_factory=smtp_factory,
                )
            )
    return notifiers


def dispatch(notifiers: list[Notifier], alerts: list[Alert]) -> list[str]:
    problems: list[str] = []
    if not alerts:
        return problems
    for notifier in notifiers:
        try:
            notifier.send(alerts)
        except Exception as exc:
            problems.append(f"{notifier.name}: {exc.__class__.__name__}: {_public_error(exc)}")
    return problems


def format_alerts(alerts: list[Alert]) -> str:
    lines = ["llm-key-watchdog alert"]
    for alert in alerts:
        lines.append(
            " ".join(
                (
                    alert.severity.upper(),
                    alert.kind,
                    alert.provider,
                    f"project={alert.project_id or '-'}",
                    f"key={alert.key_id or '-'}",
                    f"model={alert.model or '-'}",
                    alert.message,
                )
            )
        )
    return "\n".join(lines)


def payload(alerts: list[Alert]) -> dict[str, object]:
    return {
        "source": "llm-key-watchdog",
        "alerts": [
            {
                "kind": alert.kind,
                "severity": alert.severity,
                "provider": alert.provider,
                "project_id": alert.project_id,
                "key_id": alert.key_id,
                "model": alert.model,
                "region": alert.region,
                "bucket_start": utc_stamp(alert.bucket_start),
                "metric": alert.metric,
                "value": alert.value,
                "message": alert.message,
            }
            for alert in alerts
        ],
    }


def _post(client: httpx.Client, url: str, body: Mapping[str, object], *, label: str) -> None:
    try:
        response = client.post(url, json=body)
    except httpx.TimeoutException as exc:
        raise RuntimeError(f"{label} timed out") from exc
    except httpx.RequestError as exc:
        raise RuntimeError(f"{label} request failed ({exc.__class__.__name__})") from exc
    if response.status_code >= 300:
        raise RuntimeError(f"{label} returned HTTP {response.status_code}")


def _public_error(exc: Exception) -> str:
    text = str(exc)
    if "bot" in text and "telegram" in text.lower():
        return "delivery failed"
    return text[:180]
