# Work log

Last 3 to 5 milestones. Keep this file about 60 lines. Move older entries to `docs/agent-memory/archive/`. Do not load the archive unless you need that history. Brief diffs only. No logs or code.

## 2026-12-05 — CLI errors, validate, forecast

Invalid YAML and an unwritable SARIF path exit 2 and name the path. The same handling covers missing files, bad encodings, wrong config types, and provider or network failures. Added `validate`, a local month-end spend forecast, a scanner action, and a pre-commit hook. Kill-switch gates are unchanged. Squash `a728b5d` on main. Local pytest was 79 passed.

Memory stays short: this log rolls, `archive/` is not auto-loaded, and after compaction only `AGENTS.md` and the head of this file are read.

Next: only if asked. The README roadmap lists other usage routes, more providers, Mantle metrics, and a per-request log.

Open: GitHub topics were not set. No release tag yet. Forecast understates a month when lookback never stored the earlier days.
