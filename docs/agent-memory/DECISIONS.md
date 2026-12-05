# Decisions

Short ADR log. Open this file only when a past decision matters. Add an entry when a choice is made or reversed. Status is `accepted` unless noted. Supersede an entry instead of re-arguing it. No logs or code.

## D1. Local SQLite, no hosted service

Status: accepted.

State is one SQLite file (`state_path`, or `:memory:` in tests). Checks are cron or `watch`, not a daemon platform. There is nothing to sign up for.

## D2. Kill switch has three separate opt-ins

Status: accepted.

A live provider call needs `enforce.enabled`, `enforce.live`, and the process flag `--enforce`, plus an allowlist target, cooldown, hourly cap, kind, and severity. Missing any gate means notify only, or a dry-run that prints the call and the undo hint. Do not collapse these flags.

## D3. `--demo` never reads the on-disk config

Status: accepted.

`demo.py` builds a synthetic config and samples. `enforce.live` on disk cannot make the demo send a call. Demo exits 0 unless its own report has errors.

## D4. Only closed buckets are scored

Status: accepted.

A bucket whose end is still in the future is dropped so a partial hour is not compared with a full one. The first check seeds history and scores the newest closed bucket. Later checks score buckets not stored yet.

## D5. Secrets stay out of the example and out of errors

Status: accepted.

`examples/watchdog.example.yaml` has env var names, not values. `validate` prints `set` or `missing`. HTTP and notifier failures must not include admin keys or webhook URLs.

## D6. Unknown config keys are errors

Status: accepted.

`load_config` rejects unknown fields and wrong types with `ConfigError`. An empty file, comments, or YAML `null` means the defaults. Invalid YAML names the file, line, and column and the process exits 2.

## D7. Expected I/O failures are `WatchdogError`, exit 2

Status: accepted (2026-12-05).

CLI `main` catches `ConfigError` and `WatchdogError` and prints one line. SARIF writes, state open, scan paths, and git invocation go through that path. Provider HTTP failures are collected on the check report so one broken provider does not hide another.

## D8. Forecast is a local linear run-rate

Status: accepted (2026-12-05).

`forecast` uses stored `spend_usd` only. Month bounds follow `detect.off_hours.timezone`. Pace is `stored + stored * remaining / elapsed` from each provider/project's first stored bucket. Days with no row count as zero. A day budget extended across the month is a printed comparison, not a new alert. It is not an invoice.

## D9. The shipped scanner does not read the process environment

Status: accepted (2026-12-05).

`action.yml` and the pre-commit hook pass `--no-env`, so CI secrets are not reported as findings. A user can still scan env vars with the default `scan` behavior.

## D10. Do not invent provider endpoints

Status: accepted.

Each adapter docstring links the official page it implements. Cost Explorer is optional and slow. Bedrock CloudWatch rows do not name an IAM principal, so the kill switch will not guess one (`when_key_unknown` is an explicit target flag).
