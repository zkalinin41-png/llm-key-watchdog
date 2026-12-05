# Work log

Newest first. At each milestone, and before ending a turn, add a dated entry: what changed, why, what is next, and open issues. Keep entries short. Do not paste secrets.

## 2026-12-05 — CLI failures, validate, forecast

External stress test: install, demo, tests, and CI already passed. Two crashes did not.

What changed:

- Invalid YAML exits 2 and names the file, line, and column. An unwritable, missing, or directory SARIF path exits 2. Findings already printed stay on stdout.
- Same treatment for a missing or unreadable config, bad UTF-8, a non-mapping root, wrong field types, a bad state path, a missing scan path, an unreadable file or directory, and a missing `git`.
- Provider connect, timeout, non-JSON, and HTTP status errors stay in the check report. Bedrock `ClientError` codes and missing credentials do too. Notifier and live kill-switch errors omit webhook URLs and admin keys.
- `validate` prints enabled gates and `set`/`missing` for secrets. No network, no database.
- `forecast` projects stored `spend_usd` to local month-end. Missing days count as zero. A day budget is compared per provider and project. It does not alert and does not call a provider.
- `action.yml` runs `scan --no-env`. `.pre-commit-hooks.yaml` id is `llm-key-watchdog-scan`.
- README samples are from real commands, including `validate` on the example file and a forecast at `2026-12-05T20:25:56Z`.

Why: operators should see a path and a reason, and the two commands match how the tool is used (config before cron, spend pace from data already stored).

Shipped as squash merge `a728b5d` on `main`. PR checks run [47565471121](https://github.com/zkalinin41-png/llm-key-watchdog/actions/runs/47565471121). Main run [47565533581](https://github.com/zkalinin41-png/llm-key-watchdog/actions/runs/47565533581) was green for Python 3.11 and 3.12. Local `pytest` was 79 passed.

Next: only if asked. README roadmap still lists other OpenAI usage routes, Google/Mistral/OpenRouter adapters, Bedrock Mantle metrics, and a per-request log source.

Open:

- GitHub topics were not set (`llm`, `openai`, `anthropic`, `bedrock`, `security`, `cost-monitoring`, `secret-scanning`). The tools in that session could not write repo metadata.
- No release tag, so pre-commit users cannot pin `rev` to a tag yet.
- Forecast understates a month when lookback never stored the earlier days.
