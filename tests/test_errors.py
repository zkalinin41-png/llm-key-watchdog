"""CLI and I/O failures should exit 2 with a single error line, never a traceback."""

from __future__ import annotations

import os
from pathlib import Path

import httpx
import pytest
import yaml

from llm_key_watchdog.cli import main
from llm_key_watchdog.config import default_config, load_config
from llm_key_watchdog.errors import WatchdogError
from llm_key_watchdog.scan.scanner import scan_path


def _err(capsys: pytest.CaptureFixture[str]) -> str:
    captured = capsys.readouterr()
    assert "Traceback" not in captured.err
    assert "Traceback" not in captured.out
    return captured.err


def test_invalid_yaml_names_file_and_line(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "watchdog.yaml"
    path.write_text("ok: true\nfoo: bar: baz\n", encoding="utf-8")
    assert main(["validate", "--config", str(path)]) == 2
    message = _err(capsys)
    assert f"invalid YAML in {path}:2:9: mapping values are not allowed here" in message


def test_watch_and_scan_reject_invalid_yaml(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "watchdog.yaml"
    path.write_text("foo: bar: baz\n", encoding="utf-8")
    assert main(["watch", "--config", str(path), "--interval", "5"]) == 2
    assert "invalid YAML" in _err(capsys)
    assert main(["scan", str(tmp_path), "--config", str(path), "--no-env"]) == 2
    assert "invalid YAML" in _err(capsys)


def test_sarif_missing_directory(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = tmp_path / "tree"
    root.mkdir()
    target = tmp_path / "missing" / "out.sarif"
    assert main(["scan", str(root), "--no-env", "--sarif", str(target)]) == 2
    message = _err(capsys)
    assert f"cannot write SARIF report to {target}: directory does not exist" in message
    assert not target.exists()


def test_sarif_path_is_a_directory(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = tmp_path / "tree"
    root.mkdir()
    assert main(["scan", str(root), "--no-env", "--sarif", str(root)]) == 2
    assert "path is a directory" in _err(capsys)


def test_sarif_permission_denied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "tree"
    root.mkdir()
    (root / "note.txt").write_text("hello\n", encoding="utf-8")
    target = tmp_path / "out.sarif"
    real = Path.write_text

    def guarded(
        self: Path, data: str, encoding: str | None = None, errors: str | None = None, newline: str | None = None
    ) -> int:
        if self == target:
            raise PermissionError(13, "Permission denied", str(self))
        return real(self, data, encoding=encoding, errors=errors, newline=newline)

    monkeypatch.setattr(Path, "write_text", guarded)
    assert main(["scan", str(root), "--no-env", "--sarif", str(target)]) == 2
    assert f"cannot write SARIF report to {target}: permission denied" in _err(capsys)


def test_missing_config_and_directory_config(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    missing = tmp_path / "nope.yaml"
    assert main(["check", "--config", str(missing)]) == 2
    assert f"config file not found: {missing}" in _err(capsys)
    directory = tmp_path / "cfg"
    directory.mkdir()
    assert main(["check", "--config", str(directory)]) == 2
    assert f"config file not found: {directory}" in _err(capsys)


def test_unreadable_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "watchdog.yaml"
    path.write_text("state_path: state.sqlite\n", encoding="utf-8")
    if os.geteuid() == 0:
        real = Path.read_text

        def guarded(self: Path, encoding: str | None = None, errors: str | None = None) -> str:
            if self == path:
                raise PermissionError(13, "Permission denied", str(self))
            return real(self, encoding=encoding, errors=errors)

        monkeypatch.setattr(Path, "read_text", guarded)
    else:
        path.chmod(0)
    try:
        assert main(["validate", "--config", str(path)]) == 2
    finally:
        if os.geteuid() != 0:
            path.chmod(0o644)
    message = _err(capsys)
    assert "permission denied" in message
    assert str(path) in message


def test_config_is_not_utf8(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "watchdog.yaml"
    path.write_bytes(b"state_path: ok\n\xff\n")
    assert main(["validate", "--config", str(path)]) == 2
    message = _err(capsys)
    assert f"{path}: file is not valid UTF-8 at byte " in message


def test_empty_and_null_configs_use_defaults(tmp_path: Path) -> None:
    empty = tmp_path / "empty.yaml"
    empty.write_text("", encoding="utf-8")
    comments = tmp_path / "comments.yaml"
    comments.write_text("# nothing here\n", encoding="utf-8")
    null = tmp_path / "null.yaml"
    null.write_text("null\n", encoding="utf-8")
    for path in (empty, comments, null):
        loaded = load_config(str(path))
        assert loaded.state_path == default_config().state_path
        assert loaded.enforce.enabled is False
        assert loaded.enforce.live is False
        assert main(["validate", "--config", str(path)]) == 0


def test_config_root_must_be_a_mapping(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "watchdog.yaml"
    path.write_text("- a\n- list\n", encoding="utf-8")
    assert main(["check", "--config", str(path)]) == 2
    assert "config root must be a mapping" in _err(capsys)


@pytest.mark.parametrize(
    ("body", "fragment"),
    [
        ("state_path: 1\n", "state_path must be a string"),
        ("watch_interval_seconds: true\n", "watch_interval_seconds must be an integer"),
        ("providers: []\n", "providers must be a mapping"),
        ("providers:\n  openai:\n    enabled: 1\n", "enabled must be true or false"),
        ("providers:\n  openai:\n    bucket_width: weekly\n", "bucket_width must be one of"),
        ("providers:\n  openai:\n    lookback_hours: 0\n", "lookback_hours must be a positive integer"),
        ("providers:\n  bedrock:\n    regions: us-east-1\n", "regions must be a list"),
        ("detect:\n  method: mean\n", "median_mad or ewma"),
        ("detect:\n  budgets: 5\n", "budgets must be a list"),
        ("detect:\n  off_hours:\n    timezone: Not/AZone\n", "timezone is unknown"),
        ("enforce:\n  live: 'yes'\n", "live must be true or false"),
        ("enforce:\n  targets: {}\n", "targets must be a list"),
        ("scan:\n  ignore: stars\n", "ignore must be a list"),
    ],
)
def test_wrong_config_types_exit_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], body: str, fragment: str
) -> None:
    path = tmp_path / "watchdog.yaml"
    path.write_text(body, encoding="utf-8")
    assert main(["check", "--config", str(path)]) == 2
    assert fragment in _err(capsys)


def test_validate_prints_gates_and_hides_secrets(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "watchdog.yaml"
    secret = "super-secret-value"
    path.write_text(
        "\n".join(
            [
                "providers:",
                "  openai:",
                "    enabled: true",
                f"    admin_key: {secret}",
                "notify:",
                "  webhook:",
                "    enabled: true",
                f"    url: https://example.test/hook/{secret}",
                "enforce:",
                "  enabled: false",
                "  live: false",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    state = tmp_path / "absent" / "state.sqlite"
    assert main(["validate", "--config", str(path)]) == 0
    rendered = capsys.readouterr().out
    assert "enabled=true" in rendered
    assert "key=set" in rendered
    assert "url=set" in rendered
    assert "enabled=false" in rendered
    assert "live=false" in rendered
    assert secret not in rendered
    assert not state.exists()


def test_example_config_validates(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["validate", "--config", "examples/watchdog.example.yaml"]) == 0
    rendered = capsys.readouterr().out
    assert "config: examples/watchdog.example.yaml" in rendered
    assert "enabled=false" in rendered
    assert "live=false" in rendered
    assert "targets=0" in rendered


def test_state_database_parent_is_not_a_directory(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    blocker = tmp_path / "not-a-directory"
    blocker.write_text("x", encoding="utf-8")
    state = blocker / "state.sqlite"
    path = tmp_path / "watchdog.yaml"
    path.write_text(f"state_path: {state}\n", encoding="utf-8")
    assert main(["check", "--config", str(path)]) == 2
    message = _err(capsys)
    assert f"cannot open state database {state}" in message


def test_scan_missing_path_and_unreadable_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    missing = tmp_path / "gone"
    assert main(["scan", str(missing), "--no-env"]) == 2
    assert "does not exist" in _err(capsys)
    target = tmp_path / "secret.txt"
    target.write_text("hello\n", encoding="utf-8")
    real = Path.read_text

    def guarded(self: Path, encoding: str | None = None, errors: str | None = None) -> str:
        if self == target:
            raise PermissionError(13, "Permission denied", str(self))
        return real(self, encoding=encoding, errors=errors)

    monkeypatch.setattr(Path, "read_text", guarded)
    assert main(["scan", str(target), "--no-env"]) == 2
    assert "permission denied" in _err(capsys)


def test_scan_unreadable_directory(tmp_path: Path) -> None:
    locked = tmp_path / "locked"
    locked.mkdir()
    real = os.scandir

    def guarded(path: os.PathLike[str] | str) -> os.DirEntry[str]:
        if Path(path) == locked:
            raise PermissionError(13, "Permission denied", str(path))
        return real(path)  # type: ignore[return-value]

    original = os.scandir
    os.scandir = guarded  # type: ignore[assignment]
    try:
        with pytest.raises(WatchdogError, match="permission denied"):
            scan_path(locked, default_config().scan, include_env=False)
    finally:
        os.scandir = original  # type: ignore[assignment]


def test_git_history_without_git_or_a_repo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    assert main(["scan", str(empty), "--git-history", "--no-env"]) == 2
    assert "not a git work tree" in _err(capsys)

    def missing_git(*args: object, **kwargs: object) -> None:
        raise FileNotFoundError(2, "No such file or directory", "git")

    monkeypatch.setattr("llm_key_watchdog.scan.scanner.subprocess.run", missing_git)
    assert main(["scan", str(empty), "--git-history", "--no-env"]) == 2
    assert "git is not installed" in _err(capsys)


def test_check_reports_http_status_without_the_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "watchdog.yaml"
    path.write_text(
        "state_path: ':memory:'\nproviders:\n  openai:\n    enabled: true\n    admin_key: test-admin-key\n",
        encoding="utf-8",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "unauthorized"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr("llm_key_watchdog.service.make_client", lambda: client)
    try:
        assert main(["check", "--config", str(path)]) == 2
    finally:
        client.close()
    captured = capsys.readouterr()
    assert "Traceback" not in captured.out
    assert "Traceback" not in captured.err
    assert "401" in captured.out
    assert "test-admin-key" not in captured.out
    assert "test-admin-key" not in captured.err


def test_check_reports_connect_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "watchdog.yaml"
    path.write_text(
        "state_path: ':memory:'\nproviders:\n  anthropic:\n    enabled: true\n    admin_key: test-admin-key\n",
        encoding="utf-8",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("dns failed", request=request)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr("llm_key_watchdog.service.make_client", lambda: client)
    try:
        assert main(["check", "--config", str(path)]) == 2
    finally:
        client.close()
    captured = capsys.readouterr()
    assert "Traceback" not in captured.out
    assert "ConnectError" in captured.out
    assert "test-admin-key" not in captured.out


def test_packaged_scanner_entry_points() -> None:
    action = yaml.safe_load(Path("action.yml").read_text(encoding="utf-8"))
    script = action["runs"]["steps"][-1]["run"]
    assert "llm-key-watchdog" in script
    assert "--no-env" in script
    hooks = yaml.safe_load(Path(".pre-commit-hooks.yaml").read_text(encoding="utf-8"))
    assert hooks[0]["id"] == "llm-key-watchdog-scan"
    assert hooks[0]["args"] == ["scan", "--no-env"]
    assert hooks[0]["pass_filenames"] is False
