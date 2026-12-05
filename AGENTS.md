# Agent notes

Self-hosted CLI for LLM spend baselines, leaked-key scans, and an opt-in kill switch. Python 3.11+. Package `llm-key-watchdog`, version 0.1.0 in `src/llm_key_watchdog/__init__.py` and `pyproject.toml`. Not on PyPI.

## Memory

After a compaction, read only this file and the head of `docs/agent-memory/WORKLOG.md`. Open other files only when the task needs them.

Update memory at a milestone only, with a brief diff, including before you end a turn that shipped one. Never put logs, command output, or code in these files.

- `docs/agent-memory/WORKLOG.md` holds the last 3 to 5 milestones and stays about 60 lines.
- Older worklog entries move to `docs/agent-memory/archive/`. That directory is never auto-loaded.
- `docs/agent-memory/DECISIONS.md` is a short ADR, opened only when a past decision matters.
- Human docs, not loaded by default: `README.md`, `CONTRIBUTING.md`, `SECURITY.md`. No secrets.

## Layout

Paths are under `src/llm_key_watchdog/` unless noted.

| Path | Role |
| --- | --- |
| `cli.py` | check, watch, scan, validate, forecast, --demo |
| `config.py` | YAML onto defaults. Unknown keys error. validate shows set or missing. |
| `store.py` | SQLite. `:memory:` in tests. |
| `service.py` | fetch, detect, notify, plan enforcement |
| `providers/` | OpenAI, Anthropic, Bedrock |
| `detect/` | spikes, budgets, first-seen, off-hours |
| `enforce/runner.py` | Kill switch. Every gate required. |
| `scan/` | tree, git history, SARIF 2.1.0 |
| `forecast.py` | Month-end run-rate of stored spend. No network. |
| `notify/dispatch.py` | Slack, Telegram, webhook, SMTP |
| `errors.py` | ConfigError, ProviderError, WatchdogError |
| `demo.py` | Synthetic. Ignores the on-disk config. |
| `tests/fixtures/` | Offline provider JSON |
| `examples/watchdog.example.yaml` | Valid config, everything off |
| `action.yml` | scan --no-env |
| `.pre-commit-hooks.yaml` | hook id llm-key-watchdog-scan |

## Conventions

- ConfigError and WatchdogError print one line and exit 2. OS, YAML, and HTTP request errors must not escape main.
- check: 0 quiet, 1 new alert, 2 failure with no alert. scan: 0, 1 findings, 2 path, git, or SARIF. demo: 0.
- Do not guess provider endpoints. A cost row must not zero the token series, or the reverse. Drop open buckets.
- New scanner rules need a positive case and a negative case.
- Tests stay offline. No paid APIs. Do not commit `.env`, `watchdog.yaml`, or live keys.
- Kill switch needs `enforce.enabled`, `enforce.live`, and `--enforce`. Demo always dry-runs.
- Ruff E, F, I, UP, B, SIM, RUF. Line length 120. Mypy is strict on `src`.

## Commands

Setup: `python3 -m venv .venv` then `.venv/bin/pip install -e ".[dev]"`.

Lint: `.venv/bin/ruff check src tests` and `.venv/bin/ruff format --check src tests`.

Typecheck: `.venv/bin/mypy`. Test: `.venv/bin/pytest`. Demo: `.venv/bin/llm-key-watchdog --demo`.

Also run `scan . --no-env` and `validate --config examples/watchdog.example.yaml`.

CI is `.github/workflows/ci.yml` on Python 3.11 and 3.12.

Release: no script and no tag. Bump both version sites only when asked. pre-commit `rev` needs a tag or a commit. Install from a checkout or `git+https://github.com/zkalinin41-png/llm-key-watchdog.git`.
