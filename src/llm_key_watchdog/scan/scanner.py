"""Walk a tree, optional git history, and the process environment."""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from llm_key_watchdog.config import ScanConfig
from llm_key_watchdog.errors import WatchdogError, io_reason
from llm_key_watchdog.scan.patterns import find_in_line

_SKIP_SUFFIXES = {
    ".png",
    ".gif",
    ".jpg",
    ".jpeg",
    ".webp",
    ".svg",
    ".ico",
    ".pdf",
    ".zip",
    ".gz",
    ".whl",
    ".sqlite",
    ".pyc",
    ".so",
    ".dylib",
    ".exe",
}
_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
_COMMIT = re.compile(r"^commit ([0-9a-f]{7,40})$")


@dataclass(frozen=True)
class Finding:
    rule_id: str
    provider: str
    path: str
    line: int
    column: int
    redacted: str
    message: str


def redact(secret: str) -> str:
    if len(secret) <= 12:
        return secret[:4] + "..."
    return secret[:10] + "..." + secret[-4:]


def scan_path(
    root: Path,
    config: ScanConfig,
    *,
    git_history: bool = False,
    include_env: bool = True,
) -> list[Finding]:
    if not root.exists():
        raise WatchdogError(f"scan path does not exist: {root}")
    findings: list[Finding] = []
    if root.is_file():
        _scan_file(root, root.parent, config, findings, required=True)
    else:
        try:
            listing = os.scandir(root)
        except OSError as exc:
            raise WatchdogError(f"cannot read {root}: {io_reason(exc)}") from exc
        listing.close()
        _walk(root, config, findings)
        if git_history:
            _scan_git(root, config, findings)
    if include_env:
        _scan_env(config, findings)
    return findings


def is_ignored(relative: str, patterns: tuple[str, ...] | list[str]) -> bool:
    rel = relative.replace("\\", "/").strip("/")
    if not rel or rel == ".":
        return False
    for pattern in patterns:
        pat = pattern.replace("\\", "/").strip("/")
        if not pat:
            continue
        if pat.endswith("/**"):
            prefix = pat[:-3].strip("/")
            if rel == prefix or rel.startswith(prefix + "/"):
                return True
            continue
        if _glob_match(pat, rel):
            return True
    return False


def _walk(root: Path, config: ScanConfig, findings: list[Finding]) -> None:
    for dirpath, dirnames, filenames in os.walk(root):
        current = Path(dirpath)
        relative_dir = current.relative_to(root).as_posix()
        if relative_dir == ".":
            relative_dir = ""
        kept: list[str] = []
        for name in dirnames:
            rel = f"{relative_dir}/{name}" if relative_dir else name
            if not is_ignored(rel, config.ignore):
                kept.append(name)
        dirnames[:] = kept
        for name in filenames:
            rel = f"{relative_dir}/{name}" if relative_dir else name
            if is_ignored(rel, config.ignore):
                continue
            _scan_file(current / name, root, config, findings, relative=rel)


def _scan_file(
    path: Path,
    root: Path,
    config: ScanConfig,
    findings: list[Finding],
    *,
    relative: str | None = None,
    required: bool = False,
) -> None:
    if path.suffix.lower() in _SKIP_SUFFIXES:
        return
    try:
        size = path.stat().st_size
    except OSError as exc:
        if required:
            raise WatchdogError(f"cannot read {path}: {io_reason(exc)}") from exc
        return
    if size > config.max_file_bytes:
        return
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        if required:
            raise WatchdogError(f"cannot read {path}: {io_reason(exc)}") from exc
        return
    if "\0" in text:
        return
    rel = relative or path.relative_to(root).as_posix()
    _scan_text(text, rel, config, findings, message_prefix="")


def _scan_text(
    text: str,
    path: str,
    config: ScanConfig,
    findings: list[Finding],
    *,
    message_prefix: str,
    line_numbers: list[int] | None = None,
) -> None:
    lines = text.splitlines()
    for index, line in enumerate(lines, start=1):
        number = line_numbers[index - 1] if line_numbers else index
        for rule, secret, column in find_in_line(line, min_entropy=config.min_entropy):
            findings.append(
                Finding(
                    rule_id=rule.rule_id,
                    provider=rule.provider,
                    path=path,
                    line=number,
                    column=column,
                    redacted=redact(secret),
                    message=f"{message_prefix}{rule.description}: {redact(secret)}",
                )
            )


def _scan_env(config: ScanConfig, findings: list[Finding]) -> None:
    for name, value in os.environ.items():
        if not value or len(value) < 16:
            continue
        upper = name.upper()
        interesting = any(token in upper for token in ("KEY", "TOKEN", "SECRET", "PASSWORD", "CREDENTIAL"))
        if not interesting:
            continue
        for rule, secret, _column in find_in_line(value, min_entropy=config.min_entropy):
            findings.append(
                Finding(
                    rule_id=rule.rule_id,
                    provider=rule.provider,
                    path=f"<env:{name}>",
                    line=1,
                    column=1,
                    redacted=redact(secret),
                    message=f"environment variable {name} matches {rule.rule_id}: {redact(secret)}",
                )
            )


def _git(root: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["git", "-C", str(root), *args],
            check=False,
            capture_output=True,
            text=True,
        )
    except FileNotFoundError as exc:
        raise WatchdogError("git is not installed; cannot scan git history") from exc
    except OSError as exc:
        raise WatchdogError(f"cannot run git: {io_reason(exc)}") from exc


def _scan_git(root: Path, config: ScanConfig, findings: list[Finding]) -> None:
    probe = _git(root, ["rev-parse", "--is-inside-work-tree"])
    if probe.returncode != 0:
        raise WatchdogError(f"{root} is not a git work tree; cannot scan git history")
    log = _git(
        root,
        ["log", "-p", f"-n{config.git_history_max_commits}", "--all", "--"],
    )
    if log.returncode != 0:
        detail = (log.stderr or "git log failed").strip()
        raise WatchdogError(detail)
    _parse_patch(log.stdout, config, findings)


def _parse_patch(patch: str, config: ScanConfig, findings: list[Finding]) -> None:
    commit = "unknown"
    path = ""
    new_line = 0
    in_hunk = False
    for raw in patch.splitlines():
        commit_match = _COMMIT.match(raw)
        if commit_match:
            commit = commit_match.group(1)
            in_hunk = False
            continue
        if raw.startswith("+++ b/"):
            path = raw[6:]
            in_hunk = False
            continue
        if raw.startswith("+++ /dev/null"):
            path = ""
            in_hunk = False
            continue
        hunk = _HUNK.match(raw)
        if hunk:
            new_line = int(hunk.group(1))
            in_hunk = True
            continue
        if not in_hunk or not path or path == "/dev/null":
            continue
        if is_ignored(path, config.ignore):
            if raw.startswith("+") and not raw.startswith("+++"):
                new_line += 1
            continue
        if raw.startswith("+") and not raw.startswith("+++"):
            added = raw[1:]
            before = len(findings)
            _scan_text(
                added,
                path,
                config,
                findings,
                message_prefix=f"git {commit[:12]}: ",
            )
            for index in range(before, len(findings)):
                item = findings[index]
                findings[index] = Finding(
                    rule_id=item.rule_id,
                    provider=item.provider,
                    path=item.path,
                    line=new_line,
                    column=item.column,
                    redacted=item.redacted,
                    message=item.message,
                )
            new_line += 1
        elif (raw.startswith("-") and not raw.startswith("---")) or raw.startswith("\\"):
            continue
        else:
            new_line += 1


def _glob_match(pattern: str, relative: str) -> bool:
    regex = re.escape(pattern).replace(r"\*\*", ".*").replace(r"\*", "[^/]*")
    return re.fullmatch(regex, relative) is not None
