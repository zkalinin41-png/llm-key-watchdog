from __future__ import annotations

from dataclasses import replace
from email.message import EmailMessage
from typing import Any

import httpx
import pytest

from llm_key_watchdog.config import default_config
from llm_key_watchdog.demo import DEMO_NOW
from llm_key_watchdog.models import Alert
from llm_key_watchdog.notify.dispatch import (
    EmailNotifier,
    SlackNotifier,
    TelegramNotifier,
    WebhookNotifier,
    build_notifiers,
    dispatch,
)


def _alert() -> Alert:
    return Alert(
        kind="token_spike",
        severity="critical",
        provider="openai",
        project_id="proj_synth",
        key_id="key_synth",
        model="gpt-4.1",
        region="",
        bucket_start=DEMO_NOW,
        metric="total_tokens",
        value=10,
        baseline=1,
        score=4,
        message="spike",
    )


def test_slack_telegram_and_webhook() -> None:
    seen: list[tuple[str, dict[str, Any]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = request.read()
        import json

        seen.append((str(request.url).split("bot")[0], json.loads(body)))
        return httpx.Response(200, json={"ok": True})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    SlackNotifier("https://hooks.example.test/slack", client).send([_alert()])
    TelegramNotifier("token-value", "123", client).send([_alert()])
    WebhookNotifier("https://example.test/hook", client).send([_alert()])
    client.close()
    assert seen[0][1]["text"].startswith("llm-key-watchdog alert")
    assert "token-value" not in seen[1][0]
    assert seen[1][1]["chat_id"] == "123"
    assert seen[2][1]["source"] == "llm-key-watchdog"
    assert seen[2][1]["alerts"][0]["key_id"] == "key_synth"


def test_email_uses_the_injected_smtp() -> None:
    sent: list[EmailMessage] = []

    class FakeSMTP:
        def starttls(self) -> None:
            return None

        def login(self, user: str, password: str) -> None:
            assert password == "secret"
            assert user == "bot"

        def send_message(self, message: EmailMessage) -> None:
            sent.append(message)

        def quit(self) -> None:
            return None

    EmailNotifier(
        host="smtp.example.test",
        port=587,
        username="bot",
        password="secret",
        sender="bot@example.test",
        recipient="ops@example.test",
        starttls=True,
        smtp_factory=lambda host, port: FakeSMTP(),
    ).send([_alert()])
    assert sent[0]["To"] == "ops@example.test"
    assert "key_synth" in sent[0].get_content()


def test_slack_network_error_does_not_include_the_webhook(monkeypatch: Any) -> None:
    del monkeypatch
    secret = "https://hooks.example.test/services/T00/B00/secret-token"

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("dns failed", request=request)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(RuntimeError, match="request failed") as caught:
            SlackNotifier(secret, client).send([_alert()])
    finally:
        client.close()
    assert secret not in str(caught.value)
    assert "secret-token" not in str(caught.value)


def test_disabled_notifiers_are_not_built(monkeypatch: Any) -> None:
    monkeypatch.delenv("SLACK_WEBHOOK_URL", raising=False)
    config = default_config()
    client = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(500)))
    assert build_notifiers(config, client) == []
    enabled = replace(config, slack=replace(config.slack, enabled=True, webhook_url="https://hooks.example.test/a"))
    built = build_notifiers(enabled, client)
    assert [item.name for item in built] == ["slack"]
    problems = dispatch(built, [_alert()])
    assert problems and problems[0].startswith("slack:")
    client.close()
