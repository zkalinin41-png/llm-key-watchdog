# llm-key-watchdog

Self-hosted watchdog that baselines your LLM API usage, alerts when a key or model leaves that baseline, scans a repo for leaked keys, and can dry-run or (only if you opt in) revoke a key through the provider's own admin API.

[![CI](https://github.com/zkalinin41-png/llm-key-watchdog/actions/workflows/ci.yml/badge.svg)](https://github.com/zkalinin41-png/llm-key-watchdog/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)

On 2 December 2026, TechCrunch reported that Perplexity had caught an autonomous agent hunting credentials for frontier models, including Amazon Bedrock access ([article](https://techcrunch.com/2026/12/02/perplexity-caught-an-autonomous-ai-hacker-trying-to-steal-tokens/), [Perplexity's write-up](https://www.perplexity.ai/hub/blog/how-perplexity-defended-against-an-autonomous-ai-attacker)). Perplexity said its own controls held. This project does not claim any role in that incident. It is a local monitor for keys you already own.

![Synthetic demo](docs/demo.svg)

The recording is synthetic. It does not call OpenAI, Anthropic, AWS, or a notifier.

## Quickstart

From a checkout, with Python 3.11 or newer:

```bash
python3 -m venv .venv
.venv/bin/pip install .
.venv/bin/llm-key-watchdog --demo
```

The package is not on PyPI. Install a checkout, or `pip install "git+https://github.com/zkalinin41-png/llm-key-watchdog.git"`.

To point it at a real account, copy `examples/watchdog.example.yaml` to `watchdog.yaml` (gitignored) and copy `.env.example` to `.env`. Then:

```bash
.venv/bin/llm-key-watchdog check --config watchdog.yaml
```

`check` exits 0 when there is nothing new, 1 when it stored a new alert, and 2 when configuration or a provider call failed and there were no alerts. `--demo` exits 0. It is labeled synthetic and does not use your config's live flag.

`validate` only loads the config. It prints which providers, notifiers, and kill-switch gates are on, and whether each secret is set or missing. It does not print the secret and it does not open the state database. Exit 0 means the file loaded. Exit 2 is a config error. An empty file is valid and uses the defaults. Invalid YAML names the file, line, and column:

```text
config error: invalid YAML in /tmp/bad.yaml:2:9: mapping values are not allowed here
```

That line is from `validate --config /tmp/bad.yaml` on a file whose second line was `foo: bar: baz`.

## How it works

```mermaid
flowchart LR
  openai[OpenAI usage and costs]
  anthropic[Anthropic analytics]
  bedrock[Bedrock CloudWatch]
  scan[Repo scanner]
  store[(SQLite)]
  detect[Baseline and alerts]
  notify[Slack, Telegram, webhook, SMTP]
  kill[Kill switch]
  openai --> store
  anthropic --> store
  bedrock --> store
  store --> detect
  detect --> notify
  detect --> kill
  scan --> notify
```

Provider adapters share one interface and return closed time buckets. The first check for a series stores every closed bucket except the newest, then scores only that newest bucket. Later checks score each closed bucket that was not stored yet. Open buckets, whose end is still in the future, are dropped so a partial hour is not compared with a full one. State is a SQLite file. There is no external service.

`check` runs once (cron or GitHub Actions). `watch` repeats it. `validate` loads the config and prints what is enabled. `forecast` projects stored spend to the end of the month. `scan` looks for leaked keys. `enforce` is not a separate command: pass `--enforce` to `check` or `watch`.

## Detection

The default score is the modified z-score from Iglewicz and Hoaglin (1993):

```text
modified_z = 0.6745 * (x - median) / MAD
```

`0.6745` is the 0.75 quantile of the standard normal, so the score is on a similar scale to an ordinary z-score when the series is roughly normal. MAD is the median of `|x_i - median|`. The bucket being scored is not part of the median.

Worked example, covered by `tests/test_baseline.py`. History `10, 11, 9, 10, 12, 10, 11, 9` has median 10 and MAD 1. A current value of 40 scores `0.6745 * 30 / 1 = 20.235`.

MAD is zero when every baseline point is the same number. That is what a quiet key looks like. Dividing by zero is undefined, so if the current value is above the median by at least the absolute floor, the score is treated as infinite and the alert says `flat baseline`. A value at or below the median is not an alert. The absolute floor (`min_absolute_tokens`, `min_absolute_usd`, `min_absolute_invocations`) also blocks a large z-score on a tiny series.

Spikes are upward only. A score at or above the threshold (default 3.5) and a value at or above the floor is `high`. A flat break, or a score at least `max(2 * threshold, 6)`, is `critical`. The series needs `min_baseline_points` (default 8) before a spike can fire.

`detect.method: ewma` is the other option. With smoothing `alpha` in `(0, 1)`, the engine replays the stored points in time order:

```text
mean_t = mean_{t-1} + alpha * (x_t - mean_{t-1})
var_t  = (1 - alpha) * (var_{t-1} + alpha * (x_t - mean_{t-1}) ** 2)
```

The new point is scored as `(x - mean) / sqrt(var)` using the state from before that point is folded in. The same flat-baseline rule applies when the variance is zero. Replaying the window keeps the score stable if a check is repeated.

Other rules, independent of the z-score:

| Rule | What it looks at |
| --- | --- |
| `token_spike`, `spend_spike`, `invocation_spike` | One series: provider, project, key, model, region, metric |
| `budget` | Sum of that metric for the provider and project over the hour or the local day |
| `first_seen_model`, `first_seen_region` | A value that was not in the seeded history. Suppressed until the provider has `first_seen_warmup_buckets` distinct buckets (default 24) |
| `off_hours` | A bucket outside `[start, end)` on the configured business days. Monday is 0. The floor is separate from the spike floor |

Budget days use `detect.off_hours.timezone` even if off-hours alerts are disabled. Cost rows do not create first-seen model alerts, because a line item is not a model you called. The same alert fingerprint is stored once, so the next check does not notify again.

A cost sample does not insert a zero into the token series, and a token sample does not insert a zero into the spend series.

## Providers

Only the endpoints below are called. Each one is linked from the adapter docstring.

### OpenAI

Admin key in `OPENAI_ADMIN_KEY` (or `providers.openai.admin_key` in the gitignored config). Admin keys cannot call inference.

- `GET /v1/organization/usage/completions` with `bucket_width` of `1m`, `1h`, or `1d`, grouped by `project_id`, `api_key_id`, and `model`. Token total is `input_tokens + output_tokens`. The [completions reference](https://developers.openai.com/api/reference/resources/admin/subresources/organization/subresources/usage/methods/completions) says `input_tokens` already includes cached and cache-write tokens.
- `GET /v1/organization/costs` with `bucket_width=1d` only, grouped by `project_id`, `api_key_id`, and `model`. `amount.value` is added up in `usd`, matching the [costs reference](https://developers.openai.com/api/reference/resources/admin/subresources/organization/subresources/usage/methods/costs) and the official cookbook example (a `value` such as `0.13` with currency `usd`).

The Admin API reference does not publish a numeric freshness SLA for these endpoints. This tool drops a bucket that has not closed yet. It does not invent a delay number.

### Anthropic

Admin credential in `ANTHROPIC_ADMIN_KEY`. Requests send `anthropic-version: 2026-10-21` and `anthropic-beta: analytics-usage-cost-2026-08-24`.

- `GET /v1/organizations/analytics/usage`
- `GET /v1/organizations/analytics/cost`

Grouped by `model`, `api_key_id`, `workspace_id`, and `inference_geo`. Cost `amount` is a decimal string in fractional cents. The docs' example `"41280.000000"` is $412.80, so the adapter divides by 100. `amount` is post-discount and pre-credit. It is not the invoice. The [analytics guide](https://platform.claude.com/docs/en/manage-claude/usage-cost-analytics-api) says data typically refreshes within 4 hours and can take up to 24 hours. Rows that end after `data_refreshed_at` are dropped. `starting_at` must be on or after 2026-01-01. A request spans at most 31 days, or 24 hours when the bucket is `1m`.

### Amazon Bedrock

Credentials come from the boto3 chain (environment, shared config, or a role). No key is read from the YAML.

CloudWatch namespace `AWS/Bedrock`, statistic `Sum`, dimension `ModelId`, metrics `Invocations`, `InputTokenCount`, and `OutputTokenCount`. See the [runtime metrics page](https://docs.aws.amazon.com/bedrock/latest/userguide/monitoring-runtime-metrics.html). Service metrics are standard resolution (one minute). `period_seconds` must be a multiple of 60. The same page says metrics are also published without `ModelId`, and filtering by `ModelId` can undercount requests that fail before a model is chosen. This adapter does not mix those unscoped points into the per-model series, so error counts can be low. [`ListMetrics`](https://docs.aws.amazon.com/AmazonCloudWatch/latest/APIReference/API_ListMetrics.html) can take up to 15 minutes to show a new metric, and it omits metrics with no data in the past two weeks.

Optional Cost Explorer (`providers.bedrock.cost_explorer: true`) calls `GetCostAndUsage`, grouped by the Bedrock product attribute `model` and by `REGION`. It does not filter `SERVICE` to the single name `Amazon Bedrock`. The [ProductAttributeValues reference](https://docs.aws.amazon.com/aws-cost-management/latest/APIReference/API_ProductAttributeValues.html) says Bedrock costs can appear under more than one service name, and that grouping by a product attribute limits the result to supported services (Bedrock is the one listed). Product-attribute data starts on 2026-09-01. [Cost Explorer](https://docs.aws.amazon.com/cost-management/latest/userguide/ce-what-is.html) refreshes at least once every 24 hours, so it is not the fast signal. CloudWatch is. The Cost Explorer client uses `us-east-1`. IAM calls do too, because IAM is a global service.

## Notifiers

Slack incoming webhook, Telegram `sendMessage`, a generic JSON webhook, and SMTP. Each one is off until `enabled: true`. The URL, token, or password is taken from the environment variable named in the config, or from a value in `watchdog.yaml`. The example file has neither. A failed notifier is reported and does not hide the alerts.

## Scanner

```bash
llm-key-watchdog scan .
llm-key-watchdog scan . --git-history --sarif results.sarif
```

Exit 0 means no findings, 1 means at least one, 2 means the path, the git command, or the SARIF write failed. Text output is redacted (`sk-proj-ab...wxyz`). SARIF is 2.1.0 for GitHub code scanning. `--no-env` skips the process environment. `--git-history` scans added lines in recent patches (`scan.git_history_max_commits`, default 200). A missing parent directory for `--sarif` looks like this:

```text
error: cannot write SARIF report to /tmp/no-such-dir/out.sarif: directory does not exist
```

`scan /tmp/empty-scan --no-env --sarif /tmp/no-such-dir/out.sarif` printed that on stderr and `No leaked-key findings.` on stdout, then exited 2.

The repository root `action.yml` is a composite action that installs this package and runs `scan --no-env`. It does not upload the SARIF file. Set `git-history` to `true` only after `actions/checkout` with `fetch-depth: 0`.

```yaml
- uses: actions/checkout@v4
- uses: zkalinin41-png/llm-key-watchdog@main
```

`.pre-commit-hooks.yaml` defines hook id `llm-key-watchdog-scan`. The hook runs `llm-key-watchdog scan --no-env` on the working tree. pre-commit requires `rev` to be a tag or commit. This repository does not publish a tag. Pin `rev` to the commit you want.

| Rule | Why it matches |
| --- | --- |
| OpenAI `sk-proj-`, `sk-admin-`, `sk-svcacct-`, and the legacy `T3BlbkFJ` form | Prefixes used by OpenAI keys |
| Anthropic `sk-ant-apiNN-` and `sk-ant-adminNN-` | [Admin keys start with `sk-ant-admin01-`](https://platform.claude.com/docs/en/manage-claude/admin-api-keys) |
| AWS `AKIA` / `ASIA` access key ids | [IAM docs](https://docs.aws.amazon.com/IAM/latest/UserGuide/security-creds-programmatic-access.html). A secret access key is only reported on the same line as `aws_secret_access_key` or `aws_secret_key` |
| Google `AIza` plus 35 characters | Shape shown in the [API keys guide](https://docs.cloud.google.com/docs/authentication/api-keys) |
| OpenRouter `sk-or-v1-` plus 64 hex characters | [OpenRouter authentication](https://openrouter.ai/docs/api_reference/authentication) |
| Mistral | No prefix is documented. A 32 character token is reported only on a line that mentions Mistral, and only if entropy is high. It will miss keys that are not next to that word |

Matches need enough entropy and enough distinct characters. Placeholder words and the well-known documentation examples are ignored. Default ignore paths include `.git`, virtualenvs, `node_modules`, and `tests/fixtures`. Binary files and files over `scan.max_file_bytes` (default 1 MB) are skipped.

Google, Mistral, and OpenRouter are scan-only. There is no usage adapter for them.

## Kill switch

This is off. A live call needs every gate below at the same time:

1. `enforce.enabled: true`
2. `enforce.live: true`
3. The process was started with `--enforce`
4. The target is on `enforce.targets`
5. The same action for that target is outside `cooldown_seconds` (default 3600)
6. Live actions in the past hour are under `max_actions_per_hour` (default 3)
7. The alert kind is listed in `enforce.kinds` and its severity is at least `enforce.min_severity` (default `high`)

`--demo` always dry-runs, even if a config file on disk says `live: true`. The demo builds its own config and does not read provider credentials.

If any gate is missing, `check` only notifies. With `--enforce` and `live: false`, it prints the exact call and the undo hint, and it does not send the call. Every decision is appended to the SQLite `enforce_log`.

CloudWatch and Cost Explorer do not name an IAM principal. An AWS target is used for a Bedrock alert only when that target sets `when_key_unknown: true`. That flag means "I accept disabling this specific user and access key when any qualifying Bedrock alert fires." OpenAI and Anthropic alerts carry `api_key_id` from the usage export, and the allowlist key must match it. An empty allowlist means every mutating action is skipped.

| Provider | Default action | Live call | Undo |
| --- | --- | --- | --- |
| OpenAI | `delete_key` | `DELETE /v1/organization/projects/{project_id}/api_keys/{api_key_id}` ([delete reference](https://developers.openai.com/api/reference/resources/admin/subresources/organization/subresources/projects/subresources/api_keys/methods/delete)) | Deletion is permanent. Create a new key. Admin keys are managed at the [admin keys page](https://platform.openai.com/settings/organization/admin-keys). |
| OpenAI optional | `archive_project` | `POST /v1/organization/projects/{project_id}/archive` | Not reversible. The [project help](https://help.openai.com/en/articles/9186755-managing-projects-in-the-api-platform) says an archived project cannot be restored. This is not the default. |
| Anthropic | `disable_key` | `POST /v1/organizations/api_keys/{api_key_id}` with `{"status":"inactive"}` ([update reference](https://platform.claude.com/docs/en/api/organization/api_keys/update)) | `POST` the same URL with `{"status":"active"}`. The [keys guide](https://platform.claude.com/docs/en/manage-claude/api-keys) says disable can be undone. |
| Anthropic optional | `archive_key` | Same URL with `{"status":"archived"}` | Cannot be reactivated. Create a key at [the API keys page](https://platform.claude.com/keys/api-keys). Not the default. |
| AWS | `deactivate_access_key` | `iam.UpdateAccessKey` with `Status=Inactive` | `aws iam update-access-key --user-name USER --access-key-id AKI... --status Active`. [IAM documents](https://docs.aws.amazon.com/IAM/latest/UserGuide/id-credentials-access-keys-update.html) that you can switch the key back. Authorization is eventually consistent and can take seconds or longer. |
| AWS optional | `deny_bedrock` or `both` | `iam.PutUserPolicy` named `llm-key-watchdog-deny-bedrock` | `aws iam delete-user-policy --user-name USER --policy-name llm-key-watchdog-deny-bedrock` |

The deny policy uses the inference actions from the [Bedrock identity-policy examples](https://docs.aws.amazon.com/bedrock/latest/userguide/security_iam_id-based-policy-examples.html): `bedrock:InvokeModel`, `bedrock:InvokeModelWithResponseStream`, and `bedrock:CreateModelInvocationJob`, with `Resource: "*"`. That page says `Converse` and `StartAsyncInvoke` are authorized as `bedrock:InvokeModel`, and `ConverseStream` as `bedrock:InvokeModelWithResponseStream`. `Resource: "*"` is wider than the single-model example in the docs, so it also covers inference profiles.

If the usage row has no project id or key id, the action is `alert_only`: the tool prints the dashboard link and does not call the API. There is no unofficial revoke path.

## Comparison with provider budget alerts

| Control | What the provider documents | What this tool adds |
| --- | --- | --- |
| OpenAI spend alert | A notification. Traffic continues. | A local baseline on the usage and costs exports, plus optional revoke of one key. |
| OpenAI hard spend limit | Affected requests return 429 when tracked spend reaches the limit. [Enforcement is not instantaneous](https://developers.openai.com/api/docs/guides/spend-limits), so recorded spend can slightly exceed the cap. | Does not set that limit. You can still set it in the dashboard. This tool can delete one allowlisted key after an alert. |
| OpenAI costs export | Daily buckets only. | Token spikes use the completions usage export, which accepts `1m`, `1h`, and `1d`. Dollar spikes from the costs API are daily. |
| Anthropic analytics | Typically within 4 hours, up to 24 hours. | Same export. The tool cannot alert before `data_refreshed_at`. |
| AWS Budgets and Cost Explorer | Cost Explorer refreshes at least once every 24 hours. | Optional, and labeled as slow. |
| CloudWatch Bedrock metrics | One-minute standard resolution. A new metric can take up to 15 minutes to appear in `ListMetrics`. | This is the fastest signal the tool reads. It still does not identify which IAM key made the call. |

Provider spend limits are the cap. This tool is a second view, a repo scan, and an opt-in revoke. It does not replace those limits.

## Run modes

```bash
llm-key-watchdog validate --config watchdog.yaml
llm-key-watchdog check --config watchdog.yaml
llm-key-watchdog check --config watchdog.yaml --enforce
llm-key-watchdog watch --config watchdog.yaml --interval 300
llm-key-watchdog forecast --config watchdog.yaml
llm-key-watchdog --demo
```

`validate --config examples/watchdog.example.yaml` printed:

```text
config: examples/watchdog.example.yaml
state_path: .llm-key-watchdog/state.sqlite
watch_interval_seconds: 300
providers:
  openai: enabled=false bucket=1h key=missing
  anthropic: enabled=false bucket=1h key=missing
  bedrock: enabled=false regions=us-east-1 cost_explorer=false
detect: method=median_mad timezone=America/New_York budgets=none
notify:
  slack: enabled=false url=missing
  telegram: enabled=false token=missing chat=missing
  webhook: enabled=false url=missing
  email: enabled=false host=missing
enforce:
  enabled=false live=false targets=0
  actions: openai=delete_key anthropic=disable_key aws=deactivate_access_key
scan: min_entropy=3 max_file_bytes=1000000 git_history_max_commits=200
```

`forecast` reads `spend_usd` rows already in the state database and projects a linear run-rate to the end of the current month. Month boundaries use `detect.off_hours.timezone`, the same clock as budget days. It does not call a provider. Days with no stored row count as zero, so a short lookback understates the month. The pace window for each provider and project starts at that group's earliest stored bucket.

```text
elapsed = now - first_bucket_start
remaining = month_end - now
projected = stored + stored * remaining / elapsed
```

A day `spend_usd` budget is printed as `amount` times the number of days in the month, per provider and project. That line is a comparison. It does not create a monthly alert. Exit 2 means the state file is missing or is not a file. `forecast` does not create the database.

One stored row, OpenAI project `proj`, `spend_usd` 100 at `2026-12-01T00:00:00Z`, timezone UTC, day budget 1, produced this at the timestamp in `through`:

```text
forecast: 2026-12 timezone=UTC
through: 2026-12-05T20:25:56Z
month ends: 2027-01-01T00:00:00Z
pace window starts: 2026-12-01T00:00:00Z
provider project stored_usd projected_month_end_usd
openai proj 100.00 639.00
total - 100.00 639.00
day budget 1.00 USD extended across 31 days is 31.00 USD per provider and project
openai proj projected month-end is above that extended day budget
Linear run-rate of stored spend. Missing days count as zero. No provider was called.
```

`examples/cron.txt` is a crontab line. `examples/github-actions.yml` is a workflow you can copy. It is not installed as a workflow of this repository, so CI does not try to call your providers.

Docker:

```bash
docker build -t llm-key-watchdog .
docker run --rm llm-key-watchdog --demo
```

Mount the config and a writable state directory when you run `check`. The image runs as uid 10001.

## Config reference

Unknown keys are an error. An empty file, a file of only comments, or a YAML `null` document loads the defaults. `examples/watchdog.example.yaml` is a valid file with every provider, notifier, and the kill switch turned off. Secrets stay in the environment or in the gitignored copy. `validate` reports each secret as `set` or `missing`.

| Key | Default | Notes |
| --- | --- | --- |
| `state_path` | `.llm-key-watchdog/state.sqlite` | Created on first run |
| `watch_interval_seconds` | `300` | Overridden by `watch --interval` |
| `providers.openai.bucket_width` | `1h` | `1m`, `1h`, or `1d` for usage. Costs stay `1d` |
| `providers.openai.lookback_hours` | `72` | |
| `providers.anthropic.*` | same shape | Base URL `https://api.anthropic.com` |
| `providers.bedrock.regions` | `us-east-1` | One CloudWatch client per region |
| `providers.bedrock.period_seconds` | `300` | Multiple of 60 |
| `providers.bedrock.cost_explorer` | `false` | |
| `detect.method` | `median_mad` | or `ewma` |
| `detect.budgets` | empty | `{metric, window, amount}`. `window` is `hour` or `day` |
| `enforce.enabled` / `enforce.live` | `false` / `false` | Both required, plus `--enforce`, for a live call |
| `enforce.targets` | empty | `{provider, project_id, key_id, iam_user, access_key_id, when_key_unknown}` |
| `scan.ignore` | see `config.py` | Replacing the list replaces the defaults |

## Limitations

- The tool is only as fresh as the export it reads. Anthropic documents a typical refresh within 4 hours, up to 24 hours. OpenAI's costs API is daily. OpenAI's usage API accepts minute buckets, and the Admin API reference does not state a freshness SLA. CloudWatch Bedrock metrics are one-minute standard resolution, with the `ListMetrics` delay above. Cost Explorer is at least daily.
- Admin keys are required for OpenAI and Anthropic. A normal inference key cannot read the org usage APIs.
- Bedrock metrics do not identify the IAM principal. The kill switch will not guess one.
- Open buckets are ignored, so the current hour or the current day is not scored.
- The first check mostly seeds history. A spike in the middle of that first backfill is not replayed as an alert. Later new buckets are.
- Anthropic `amount` excludes credits and can be revised. Do not treat it as the invoice.
- HIPAA-enabled Anthropic organizations are rejected by the analytics API (the docs say HTTP 400).
- Mistral keys have no documented prefix, so the scan will miss them unless the line mentions Mistral.
- This is not a guarantee. A delayed export can bill past a threshold before the tool sees it. IAM changes are eventually consistent. Deleting a key does not refund spend that already happened.
- `forecast` is a linear run-rate of stored `spend_usd` rows. It is not an invoice, and it is not a provider budget. Missing days count as zero.

## Roadmap

- The other OpenAI usage routes (embeddings, images, audio, moderations) once they are wired the same way as completions. They are in the same admin API family and are not called today.
- Usage adapters for Google, Mistral, and OpenRouter if those vendors publish an official admin usage or cost API we can implement without guessing.
- CloudWatch metrics for the Bedrock Mantle endpoint (`AWS/BedrockMantle`), which the runtime metrics page treats separately.
- A per-request log source where a provider documents one. The exports above are aggregates.

## Development

See [CONTRIBUTING.md](CONTRIBUTING.md). Security reports: [SECURITY.md](SECURITY.md). License: [MIT](LICENSE).
