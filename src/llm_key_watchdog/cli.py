"""Command line interface."""

from __future__ import annotations

import argparse
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from llm_key_watchdog import __version__
from llm_key_watchdog.config import ScanConfig, describe_config, load_config, resolve_config_path
from llm_key_watchdog.demo import DEMO_NOW, synthetic_config, synthetic_samples
from llm_key_watchdog.errors import ConfigError, WatchdogError
from llm_key_watchdog.forecast import format_forecast, project_month
from llm_key_watchdog.scan.sarif import write_sarif
from llm_key_watchdog.scan.scanner import scan_path
from llm_key_watchdog.service import check_exit_code, run_check
from llm_key_watchdog.store import Store


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    command_demo = bool(getattr(args, "demo", False)) and args.command == "check"
    if args.command == "watch" and args.demo:
        print("watch does not accept --demo. Run `llm-key-watchdog --demo` once.", file=sys.stderr)
        return 2
    try:
        if args.command == "scan":
            return _scan(args)
        if (args.command is None and args.demo) or command_demo:
            return _demo()
        if args.command == "check":
            return _check(args)
        if args.command == "watch":
            return _watch(args)
        if args.command == "validate":
            return _validate(args)
        if args.command == "forecast":
            return _forecast(args)
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2
    except WatchdogError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    parser.print_help()
    return 2


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="llm-key-watchdog",
        description="Watch LLM API spend, scan for leaked keys, and dry-run a kill switch.",
    )
    parser.add_argument("--version", action="version", version=f"llm-key-watchdog {__version__}")
    parser.add_argument(
        "--demo",
        action="store_true",
        help="Run one offline pass on synthetic data and print a dry-run kill switch.",
    )
    sub = parser.add_subparsers(dest="command")

    check = sub.add_parser("check", help="Fetch once, score, notify, and exit.")
    check.add_argument("--config")
    check.add_argument("--enforce", action="store_true", help="Evaluate the kill switch.")
    check.add_argument("--demo", action="store_true", help="Ignore live providers and run the synthetic scenario.")

    watch = sub.add_parser("watch", help="Run check on an interval.")
    watch.add_argument("--config")
    watch.add_argument("--enforce", action="store_true")
    watch.add_argument("--interval", type=int, help="Seconds between checks. Defaults to config.")

    scan = sub.add_parser("scan", help="Scan a tree for provider API keys.")
    scan.add_argument("path", nargs="?", default=".")
    scan.add_argument("--config")
    scan.add_argument("--git-history", action="store_true", help="Also scan recent git patches.")
    scan.add_argument("--sarif", help="Write a SARIF 2.1.0 report to this path.")
    scan.add_argument("--no-env", action="store_true", help="Do not scan process environment variables.")

    validate = sub.add_parser("validate", help="Load the config and print what it enables. No network.")
    validate.add_argument("--config")

    forecast = sub.add_parser("forecast", help="Project stored spend to the end of the month. No network.")
    forecast.add_argument("--config")
    return parser


def _demo() -> int:
    config = synthetic_config()
    report = run_check(
        config,
        now=DEMO_NOW,
        enforce_flag=True,
        demo=True,
        samples=synthetic_samples(),
    )
    return check_exit_code(report, demo=True)


def _check(args: argparse.Namespace) -> int:
    config = load_config(_config_path(args))
    report = run_check(config, enforce_flag=bool(args.enforce))
    return check_exit_code(report, demo=False)


def _watch(args: argparse.Namespace) -> int:
    config = load_config(_config_path(args))
    interval = args.interval or config.watch_interval_seconds
    if interval <= 0:
        print("interval must be a positive number of seconds", file=sys.stderr)
        return 2
    while True:
        try:
            run_check(config, enforce_flag=bool(args.enforce))
        except KeyboardInterrupt:
            return 0
        try:
            time.sleep(interval)
        except KeyboardInterrupt:
            return 0


def _scan(args: argparse.Namespace) -> int:
    scan_config: ScanConfig = load_config(_config_path(args)).scan
    findings = scan_path(
        Path(args.path),
        scan_config,
        git_history=bool(args.git_history),
        include_env=not bool(args.no_env),
    )
    for finding in findings:
        print(f"{finding.path}:{finding.line}:{finding.column}: {finding.rule_id} {finding.redacted}")
    if not findings:
        print("No leaked-key findings.")
    if args.sarif:
        write_sarif(Path(args.sarif), findings)
    return 1 if findings else 0


def _validate(args: argparse.Namespace) -> int:
    source = resolve_config_path(_config_path(args))
    config = load_config(source)
    label = source if source else "defaults (no config file)"
    print(describe_config(config, label), end="")
    return 0


def _forecast(args: argparse.Namespace) -> int:
    config = load_config(_config_path(args))
    path = config.state_path
    if path != ":memory:":
        target = Path(path)
        if not target.exists():
            print(f"state database not found: {path}", file=sys.stderr)
            print("Run check once so closed cost buckets are stored.", file=sys.stderr)
            return 2
        if not target.is_file():
            print(f"state database is not a file: {path}", file=sys.stderr)
            return 2
    store = Store(path, create=False)
    try:
        text = format_forecast(project_month(config, store, now=datetime.now(UTC)))
    finally:
        store.close()
    print(text, end="")
    return 0


def _config_path(args: argparse.Namespace) -> str | None:
    sub = getattr(args, "config", None)
    if isinstance(sub, str) and sub:
        return sub
    return None
