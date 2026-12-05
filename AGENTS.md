# Agent notes

Self-hosted CLI that baselines LLM spend, scans a tree for leaked keys, and can dry-run or (only with three separate opt-ins) revoke a key. Python 3.11+. Package name `llm-key-watchdog`. Version is `src/llm_key_watchdog/__init__.py` and `pyproject.toml` (currently 0.1.0). Not on PyPI.

## Memory

Update these at each milestone and before you end a turn:

- [docs/agent-memory/WORKLOG.md](docs/agent-memory/WORKLOG.md) — what changed, why, what is next, open issues
- [docs/agent-memory/DECISIONS.md](docs/agent-memory/DECISIONS.md) — short ADR when a decision is new or reversed

Also read [README.md](README.md), [CONTRIBUTING.md](CONTRIBUTING.md), and [SECURITY.md](SECURITY.md). Do not put secrets in any of them.

## Layout

| Path | Role |
| --- | --- |
| `src/llm_key_watchdog/cli.py` | `check`, `watch`, `scan`, `validate`, `forecast`, `--demo` |
| `config.py` | YAML merge onto defaults. Unknown keys error. Secrets are `set` or `missing` in `validate`. |
| `store.py` | SQLite at `state_path`. `:memory:` is allowed. |
| `service.py` | One check: fetch, detect, notify, plan enforcement |
| `providers/` | OpenAI, Anthropic, Bedrock. Shared `UsageProvider` in `providers/base.py`. |
| `detect/` | Spikes, budgets, first-seen, off-hours |
| `enforce/runner.py` | Kill switch. Live calls need every gate. |
| `scan/` | Tree walk, git history, SARIF 2.1.0 |
| `forecast.py` | Month-end linear run-rate of stored `spend_usd`. No network. |
| `notify/dispatch.py` | Slack, Telegram, webhook, SMTP. Failures are warnings. |
| `errors.py` | `ConfigError`, `ProviderError`, `WatchdogError`. `io_reason` for OS errors. |
| `demo.py` | Synthetic config and samples. Ignores the on-disk config. |
| `tests/fixtures/` | Recorded provider JSON. Offline tests only. |
| `examples/watchdog.example.yaml` | Valid config. Everything off. |
| `action.yml` | Composite action: `scan --no-env` |
| `.pre-commit-hooks.yaml` | Hook id `llm-key-watchdog-scan` |

## Conventions

- Expected failures raise `WatchdogError` or `ConfigError`. The CLI prints one line and exits 2. Do not let `OSError`, `yaml.YAMLError`, or `httpx.RequestError` escape `main`.
- Exit codes: `check` is 0 (quiet), 1 (new alert), 2 (config or provider failure with no alert). `scan` is 0, 1 (findings), 2 (path, git, or SARIF write). `--demo` is 0.
- Provider requests stay on the documented endpoints in the adapter docstring. Update the fixture when the request changes. Do not guess an endpoint.
- A cost row must not insert a zero into the token series, or the reverse.
- Open buckets (`bucket_end` in the future) are dropped.
- New scanner rules need a positive case and a negative case (placeholder, low entropy, or a documented example).
- Tests use `httpx.MockTransport` and fake AWS clients. No paid API calls.
- Do not commit `.env`, `watchdog.yaml`, or live keys. Redact scanner output.
- Kill switch stays off unless `enforce.enabled`, `enforce.live`, and `--enforce` are all set. `--demo` always dry-runs. Tests cover dry-run and a mocked live path.
- Ruff selects E, F, I, UP, B, SIM, RUF. Line length 120. Mypy is strict on `src` only.

## Commands

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/ruff check src tests
.venv/bin/ruff format --check src tests
.venv/bin/mypy
.venv/bin/pytest
.venv/bin/llm-key-watchdog scan . --no-env
.venv/bin/llm-key-watchdog validate --config examples/watchdog.example.yaml
.venv/bin/llm-key-watchdog --demo
```

CI (`.github/workflows/ci.yml`) runs that ruff, mypy, pytest, and scan pair on Python 3.11 and 3.12.

There is no release script and no git tag. Shipping is a version bump in both version sites, a changelog note in the worklog, and a tag only when a human asks. `pre-commit` needs that tag or a commit in `rev`. Install from a checkout or `git+https://github.com/zkalinin41-png/llm-key-watchdog.git`.
