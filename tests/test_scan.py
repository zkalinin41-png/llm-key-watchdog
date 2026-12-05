from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from llm_key_watchdog.config import default_config
from llm_key_watchdog.scan.patterns import shannon_entropy
from llm_key_watchdog.scan.sarif import render_sarif
from llm_key_watchdog.scan.scanner import is_ignored, scan_path
from tests.conftest import ROOT

# Secrets are concatenated so this source file does not contain a contiguous key.
OPENAI = "sk-proj-" + "aB7kQ2mN9pL4sD8wX3cV6tY1uE5iO0rT" + "hJ6gF2dS8aZ4xC7vB1nM5kP"
ANTHROPIC = "sk-ant-api03-" + "Qwerty1234567890abcdEFGHijkl"
OPENROUTER = "sk-or-v1-" + ("0123456789abcdef" * 4)
GOOGLE = "AIza" + "SyA1234567890_bcdefghijklmnopqrSTUV"
AWS_SECRET = "aws_secret_access_key=" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8s9T0"
MISTRAL = "MISTRAL_API_KEY=" + "aB3dE6gH9jK2mN5p" + "Q8rT1vW4xZ7cF0qL"


def test_entropy_of_a_repeated_string_is_zero() -> None:
    assert shannon_entropy("aaaa") == 0


def test_scan_finds_prefixed_keys_and_redacts_them(tmp_path: Path) -> None:
    aws_id = "AKIA" + "1B2C3D4E5F6G7H8I"
    (tmp_path / "secrets.env").write_text(
        "\n".join([OPENAI, ANTHROPIC, OPENROUTER, GOOGLE, aws_id, AWS_SECRET, MISTRAL]),
        encoding="utf-8",
    )
    (tmp_path / "noise.txt").write_text(
        "\n".join(
            [
                "sk-proj-short",
                "AIza" + "SyDaGmWKa4JsXZ-HjGw7ISLn_3namBGewQe",
                "not a key",
                "MISTRAL_API_KEY=" + "exampleexampleexampleexampleex",
                "aws_secret_access_key=" + ("A" * 40),
            ]
        ),
        encoding="utf-8",
    )
    findings = scan_path(tmp_path, default_config().scan, include_env=False)
    rules = {finding.rule_id for finding in findings}
    assert rules == {
        "openai-project-key",
        "anthropic-api-key",
        "openrouter-api-key",
        "google-api-key",
        "aws-access-key-id",
        "aws-secret-access-key",
        "mistral-studio-key",
    }
    rendered = "\n".join(finding.message for finding in findings)
    assert OPENAI not in rendered
    assert aws_id not in rendered
    assert all("..." in finding.redacted for finding in findings)


def test_default_ignore_skips_fixtures() -> None:
    assert is_ignored("tests/fixtures/openai/costs.json", default_config().scan.ignore)


def test_repository_scan_is_clean() -> None:
    findings = scan_path(ROOT, default_config().scan, include_env=False)
    assert findings == []


def test_sarif_shape(tmp_path: Path) -> None:
    (tmp_path / "key.txt").write_text(OPENAI + "\n", encoding="utf-8")
    findings = scan_path(tmp_path, default_config().scan, include_env=False)
    document = json.loads(render_sarif(findings))
    assert document["version"] == "2.1.0"
    result = document["runs"][0]["results"][0]
    assert result["ruleId"] == "openai-project-key"
    assert result["level"] == "error"
    assert OPENAI not in json.dumps(document)
    region = result["locations"][0]["physicalLocation"]["region"]
    assert region["startLine"] == 1
    assert region["startColumn"] >= 1


def test_git_history_finds_a_removed_key(tmp_path: Path) -> None:
    env = os.environ.copy()
    env["GIT_AUTHOR_NAME"] = "Test"
    env["GIT_AUTHOR_EMAIL"] = "test@example.com"
    env["GIT_COMMITTER_NAME"] = "Test"
    env["GIT_COMMITTER_EMAIL"] = "test@example.com"
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
    secret = tmp_path / "leaked.txt"
    secret.write_text(OPENAI + "\n", encoding="utf-8")
    subprocess.run(["git", "add", "leaked.txt"], cwd=tmp_path, check=True, capture_output=True, env=env)
    subprocess.run(["git", "commit", "-m", "add"], cwd=tmp_path, check=True, capture_output=True, env=env)
    secret.unlink()
    subprocess.run(["git", "add", "leaked.txt"], cwd=tmp_path, check=True, capture_output=True, env=env)
    subprocess.run(["git", "commit", "-m", "remove"], cwd=tmp_path, check=True, capture_output=True, env=env)
    quiet = scan_path(tmp_path, default_config().scan, include_env=False)
    history = scan_path(tmp_path, default_config().scan, include_env=False, git_history=True)
    assert quiet == []
    assert any(item.rule_id == "openai-project-key" for item in history)
    assert all(OPENAI not in item.message for item in history)


def test_invalid_utf8_does_not_hide_an_ascii_key(tmp_path: Path) -> None:
    (tmp_path / "mixed.txt").write_bytes(b"\xff" + OPENAI.encode("ascii") + b"\n")
    findings = scan_path(tmp_path, default_config().scan, include_env=False)
    assert any(item.rule_id == "openai-project-key" for item in findings)


def test_env_scan(monkeypatch: object) -> None:
    # monkeypatch fixture is typed loosely here to keep the secret out of a long literal.
    from pytest import MonkeyPatch

    assert isinstance(monkeypatch, MonkeyPatch)
    monkeypatch.setenv("OPENAI_API_KEY", OPENAI)
    monkeypatch.setenv("PATH", "/usr/bin")
    findings = scan_path(Path("."), default_config().scan, include_env=True)
    env_hits = [item for item in findings if item.path == "<env:OPENAI_API_KEY>"]
    assert env_hits
    assert OPENAI not in env_hits[0].message
