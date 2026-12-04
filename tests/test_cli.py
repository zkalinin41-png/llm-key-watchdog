from __future__ import annotations

import io
from dataclasses import replace
from pathlib import Path

import pytest
from rich.console import Console

from llm_key_watchdog.cli import main
from llm_key_watchdog.config import load_config
from llm_key_watchdog.demo import DEMO_NOW, synthetic_config, synthetic_samples
from llm_key_watchdog.errors import ConfigError
from llm_key_watchdog.service import run_check


def test_demo_is_offline_and_exits_zero(capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*args: object, **kwargs: object) -> None:
        raise AssertionError("demo tried to use the network")

    monkeypatch.setattr("llm_key_watchdog.http.make_client", boom)
    monkeypatch.setattr("llm_key_watchdog.enforce.runner._http_client", boom)
    monkeypatch.setattr("llm_key_watchdog.enforce.runner._aws_client", boom)
    assert main(["--demo"]) == 0
    output = capsys.readouterr().out.replace("\n", "")
    assert "SYNTHETIC" in output
    assert "DRY RUN" in output
    assert "not sent" in output
    assert "key_synth" in output
    assert "gpt-leak-sim" in output
    assert "DELETE" in output
    assert "/organization/projects/proj_synth/api_keys/key_synth" in output


def test_check_demo_matches_top_level(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["check", "--demo"]) == 0
    assert "SYNTHETIC" in capsys.readouterr().out


def test_check_without_providers_exits_2(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    path = tmp_path / "watchdog.yaml"
    path.write_text("state_path: ':memory:'\n", encoding="utf-8")
    assert main(["check", "--config", str(path)]) == 2
    assert "no providers enabled" in capsys.readouterr().out


def test_unknown_config_field(tmp_path: Path) -> None:
    path = tmp_path / "watchdog.yaml"
    path.write_text("not_a_field: true\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(str(path))


def test_duplicate_alerts_are_suppressed(tmp_path: Path) -> None:
    config = replace(synthetic_config(), state_path=str(tmp_path / "state.sqlite"))
    samples = synthetic_samples()
    sink = Console(file=io.StringIO(), force_terminal=False, width=100)
    first = run_check(config, now=DEMO_NOW, demo=True, samples=samples, enforce_flag=True, console=sink)
    second = run_check(config, now=DEMO_NOW, demo=True, samples=samples, enforce_flag=True, console=sink)
    assert first.alerts
    assert second.alerts == []


def test_scan_command_exit_codes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    assert main(["scan", str(empty), "--no-env"]) == 0
    secret = "sk-proj-" + ("aB7kQ2" * 10)
    (tmp_path / "leak.txt").write_text(secret + "\n", encoding="utf-8")
    assert main(["scan", str(tmp_path / "leak.txt"), "--no-env"]) == 1
    rendered = capsys.readouterr().out
    assert secret not in rendered
    assert "openai-project-key" in rendered


def test_example_config_loads() -> None:
    loaded = load_config("examples/watchdog.example.yaml")
    assert loaded.openai.enabled is False
    assert loaded.enforce.enabled is False
    assert loaded.enforce.live is False
