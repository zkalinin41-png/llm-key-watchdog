from __future__ import annotations

import json
from dataclasses import replace
from datetime import timedelta
from typing import Any

import httpx

from llm_key_watchdog.config import EnforceTarget
from llm_key_watchdog.demo import DEMO_NOW, synthetic_config
from llm_key_watchdog.enforce.aws_actions import DENY_POLICY, POLICY_NAME
from llm_key_watchdog.enforce.runner import plan_actions, set_aws_factory
from llm_key_watchdog.models import Alert
from llm_key_watchdog.store import Store


def _alert(**overrides: object) -> Alert:
    payload: dict[str, object] = {
        "kind": "token_spike",
        "severity": "critical",
        "provider": "openai",
        "project_id": "proj_synth",
        "key_id": "key_synth",
        "model": "gpt-4.1",
        "region": "",
        "bucket_start": DEMO_NOW,
        "metric": "total_tokens",
        "value": 6_000_000.0,
        "baseline": 100_000.0,
        "score": None,
        "message": "spike",
    }
    payload.update(overrides)
    return Alert(**payload)  # type: ignore[arg-type]


def test_dry_run_prints_delete_and_does_not_call_http(monkeypatch: Any) -> None:
    def boom() -> httpx.Client:
        raise AssertionError("dry-run must not open HTTP")

    monkeypatch.setattr("llm_key_watchdog.enforce.runner._http_client", boom)
    config = replace(
        synthetic_config(),
        enforce=replace(synthetic_config().enforce, live=False),
    )
    store = Store(":memory:")
    actions = plan_actions(config, store, [_alert()], mode="dry_run", now=DEMO_NOW)
    store.close()
    assert len(actions) == 1
    assert actions[0].executed is False
    assert actions[0].dry_run is True
    assert actions[0].call.startswith("DELETE ")
    assert "/organization/projects/proj_synth/api_keys/key_synth" in actions[0].call
    assert "permanent" in actions[0].undo_hint
    assert "archive" not in actions[0].call


def test_live_delete_calls_the_admin_endpoint() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"id": "key_synth", "deleted": True})

    client = httpx.Client(transport=httpx.MockTransport(handler))

    def factory() -> httpx.Client:
        return client

    from llm_key_watchdog.enforce import runner

    original = runner._http_client
    runner._http_client = factory  # type: ignore[method-assign]
    try:
        config = synthetic_config()
        config = replace(
            config,
            openai=replace(config.openai, admin_key="test-admin"),
            enforce=replace(config.enforce, enabled=True, live=True),
        )
        store = Store(":memory:")
        actions = plan_actions(config, store, [_alert()], mode="live", now=DEMO_NOW)
        store.close()
    finally:
        runner._http_client = original  # type: ignore[method-assign]
        client.close()
    assert actions[0].executed is True
    assert actions[0].dry_run is False
    assert seen[0].method == "DELETE"
    assert seen[0].url.path.endswith("/organization/projects/proj_synth/api_keys/key_synth")
    assert seen[0].headers["authorization"] == "Bearer test-admin"


def test_missing_allowlist_skips_without_http(monkeypatch: Any) -> None:
    monkeypatch.setattr(
        "llm_key_watchdog.enforce.runner._http_client",
        lambda: (_ for _ in ()).throw(AssertionError("http")),
    )
    config = replace(synthetic_config(), enforce=replace(synthetic_config().enforce, targets=()))
    store = Store(":memory:")
    actions = plan_actions(config, store, [_alert()], mode="live", now=DEMO_NOW)
    store.close()
    assert actions[0].skipped_reason == "not allowlisted"
    assert actions[0].executed is False


def test_anthropic_live_disables_instead_of_archiving() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"id": "apikey_synth", "status": "inactive"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    from llm_key_watchdog.enforce import runner

    original = runner._http_client
    runner._http_client = lambda: client  # type: ignore[method-assign, assignment]
    try:
        config = synthetic_config()
        config = replace(
            config,
            anthropic=replace(config.anthropic, admin_key="ant-admin"),
            enforce=replace(
                config.enforce,
                enabled=True,
                live=True,
                anthropic_action="disable_key",
                targets=(EnforceTarget(provider="anthropic", key_id="apikey_synth"),),
            ),
        )
        store = Store(":memory:")
        actions = plan_actions(
            config,
            store,
            [_alert(provider="anthropic", project_id="wrkspc_synth", key_id="apikey_synth")],
            mode="live",
            now=DEMO_NOW,
        )
        store.close()
    finally:
        runner._http_client = original  # type: ignore[method-assign]
        client.close()
    assert actions[0].action == "disable_key"
    assert actions[0].executed is True
    assert seen[0].method == "POST"
    assert json_body(seen[0]) == {"status": "inactive"}
    assert "active" in actions[0].undo_hint


def test_aws_dry_run_and_live(monkeypatch: Any) -> None:
    class IAM:
        def __init__(self) -> None:
            self.calls: list[tuple[str, dict[str, Any]]] = []

        def update_access_key(self, **kwargs: Any) -> dict[str, str]:
            self.calls.append(("update", kwargs))
            return {}

        def put_user_policy(self, **kwargs: Any) -> dict[str, str]:
            self.calls.append(("put", kwargs))
            return {}

    iam = IAM()
    set_aws_factory(lambda service, region: iam)
    try:
        config = synthetic_config()
        config = replace(
            config,
            enforce=replace(
                config.enforce,
                enabled=True,
                live=False,
                aws_action="both",
                targets=(
                    EnforceTarget(
                        provider="aws",
                        iam_user="ci-bot",
                        access_key_id="AKIA" + "1B2C3D4E5F6G7H8I",
                        when_key_unknown=True,
                    ),
                ),
            ),
        )
        alert = _alert(provider="bedrock", project_id="", key_id="", region="us-east-1")
        store = Store(":memory:")
        dry = plan_actions(config, store, [alert], mode="dry_run", now=DEMO_NOW)
        assert iam.calls == []
        assert {item.action for item in dry} == {"deactivate_access_key", "deny_bedrock"}
        assert any("UpdateAccessKey" in item.call for item in dry)
        assert any("not sent" not in item.undo_hint for item in dry)
        live_config = replace(config, enforce=replace(config.enforce, live=True))
        live = plan_actions(live_config, store, [alert], mode="live", now=DEMO_NOW + timedelta(hours=2))
        store.close()
    finally:
        set_aws_factory(None)
    assert all(item.executed for item in live)
    assert iam.calls[0][0] == "update"
    assert iam.calls[0][1]["Status"] == "Inactive"
    assert iam.calls[1][0] == "put"
    assert iam.calls[1][1]["PolicyName"] == POLICY_NAME
    document = json_loads(iam.calls[1][1]["PolicyDocument"])
    assert document["Statement"][0]["Action"] == DENY_POLICY["Statement"][0]["Action"]
    assert document["Statement"][0]["Resource"] == "*"


def test_cooldown_blocks_a_second_live_call() -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(200, json={"deleted": True})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    from llm_key_watchdog.enforce import runner

    original = runner._http_client
    runner._http_client = lambda: client  # type: ignore[method-assign, assignment]
    try:
        config = synthetic_config()
        config = replace(
            config,
            openai=replace(config.openai, admin_key="test-admin"),
            enforce=replace(config.enforce, live=True, cooldown_seconds=3600, max_actions_per_hour=3),
        )
        store = Store(":memory:")
        first = plan_actions(config, store, [_alert()], mode="live", now=DEMO_NOW)
        second = plan_actions(config, store, [_alert()], mode="live", now=DEMO_NOW + timedelta(minutes=5))
        store.close()
    finally:
        runner._http_client = original  # type: ignore[method-assign]
        client.close()
    assert first[0].executed is True
    assert second[0].executed is False
    assert "cooldown" in second[0].skipped_reason
    assert calls["n"] == 1


def test_live_http_and_iam_errors_are_skipped() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("dns failed", request=request)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    denied = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(429, json={"error": "slow"})))
    from llm_key_watchdog.enforce import runner

    original = runner._http_client
    runner._http_client = lambda: client  # type: ignore[method-assign, assignment]
    try:
        config = synthetic_config()
        config = replace(
            config,
            openai=replace(config.openai, admin_key="test-admin"),
            enforce=replace(config.enforce, enabled=True, live=True),
        )
        store = Store(":memory:")
        actions = plan_actions(config, store, [_alert()], mode="live", now=DEMO_NOW)
        runner._http_client = lambda: denied  # type: ignore[method-assign, assignment]
        later = plan_actions(config, store, [_alert()], mode="live", now=DEMO_NOW + timedelta(hours=2))
        store.close()
    finally:
        runner._http_client = original  # type: ignore[method-assign]
        client.close()
        denied.close()
    assert actions[0].executed is False
    assert "ConnectError" in actions[0].skipped_reason
    assert "test-admin" not in actions[0].skipped_reason
    assert later[0].executed is False
    assert "429" in later[0].skipped_reason

    class ClientError(Exception):
        def __init__(self) -> None:
            super().__init__("denied")
            self.response = {"Error": {"Code": "AccessDenied"}}

    class IAM:
        def update_access_key(self, **kwargs: Any) -> None:
            raise ClientError()

    set_aws_factory(lambda service, region: IAM())
    try:
        aws_config = replace(
            synthetic_config(),
            enforce=replace(
                synthetic_config().enforce,
                enabled=True,
                live=True,
                targets=(
                    EnforceTarget(
                        provider="aws",
                        iam_user="ci-bot",
                        access_key_id="AKIA" + "1B2C3D4E5F6G7H8I",
                        when_key_unknown=True,
                    ),
                ),
            ),
        )
        store = Store(":memory:")
        aws_actions = plan_actions(
            aws_config,
            store,
            [_alert(provider="bedrock", project_id="", key_id="", region="us-east-1")],
            mode="live",
            now=DEMO_NOW,
        )
        store.close()
    finally:
        set_aws_factory(None)
    assert aws_actions[0].executed is False
    assert "AccessDenied" in aws_actions[0].skipped_reason


def json_body(request: httpx.Request) -> object:
    return json.loads(request.content.decode())


def json_loads(raw: str) -> dict[str, Any]:
    loaded = json.loads(raw)
    assert isinstance(loaded, dict)
    return loaded
