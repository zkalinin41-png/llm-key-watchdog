# Contributing

This project uses Python 3.11 or newer.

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

Tests are offline. Provider responses live in `tests/fixtures/` and are replayed with `httpx.MockTransport`. AWS clients are fakes. Do not add a test that calls a paid API.

Do not commit secrets, `.env`, or `watchdog.yaml`. New scanner patterns need a positive fixture and a negative case (placeholder, low entropy, or a documented example).

If you change a provider request, link the official doc in the module docstring and update the fixture. Do not guess an endpoint.

The kill switch stays off unless `enforce.enabled` and `enforce.live` are both true and the user passes `--enforce`. Tests must cover the dry-run path and the live path. The live path uses a mock.
