"""Local SQLite state. No network service is required."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from llm_key_watchdog.errors import WatchdogError, io_reason
from llm_key_watchdog.models import Alert, PlannedAction, utc_stamp


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class Store:
    def __init__(self, path: str, *, create: bool = True) -> None:
        self.path = path
        try:
            if path != ":memory:":
                target = Path(path)
                if create:
                    target.parent.mkdir(parents=True, exist_ok=True)
                elif not target.is_file():
                    raise WatchdogError(f"state database not found: {path}")
            self._conn = sqlite3.connect(path)
            self._conn.row_factory = sqlite3.Row
            self._init()
        except WatchdogError:
            raise
        except (OSError, sqlite3.Error) as exc:
            conn = getattr(self, "_conn", None)
            if conn is not None:
                conn.close()
            raise WatchdogError(f"cannot open state database {path}: {io_reason(exc)}") from exc

    def close(self) -> None:
        self._conn.close()

    def _init(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS observations (
                series_key TEXT NOT NULL,
                bucket_start TEXT NOT NULL,
                value REAL NOT NULL,
                PRIMARY KEY (series_key, bucket_start)
            );
            CREATE TABLE IF NOT EXISTS seen (
                provider TEXT NOT NULL,
                kind TEXT NOT NULL,
                value TEXT NOT NULL,
                first_seen TEXT NOT NULL,
                PRIMARY KEY (provider, kind, value)
            );
            CREATE TABLE IF NOT EXISTS alerts (
                fingerprint TEXT PRIMARY KEY,
                created_at TEXT NOT NULL,
                payload TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS enforce_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                provider TEXT NOT NULL,
                target TEXT NOT NULL,
                action TEXT NOT NULL,
                dry_run INTEGER NOT NULL,
                executed INTEGER NOT NULL,
                undo_hint TEXT NOT NULL,
                detail TEXT NOT NULL
            );
            """
        )
        self._conn.commit()

    def buckets(self, series_key: str) -> set[str]:
        rows = self._conn.execute(
            "SELECT bucket_start FROM observations WHERE series_key = ?",
            (series_key,),
        ).fetchall()
        return {str(row["bucket_start"]) for row in rows}

    def values_before(self, series_key: str, bucket_start: str) -> list[float]:
        rows = self._conn.execute(
            """
            SELECT value FROM observations
            WHERE series_key = ? AND bucket_start < ?
            ORDER BY bucket_start ASC
            """,
            (series_key, bucket_start),
        ).fetchall()
        return [float(row["value"]) for row in rows]

    def upsert(self, series_key: str, bucket_start: str, value: float) -> None:
        self._conn.execute(
            """
            INSERT INTO observations (series_key, bucket_start, value)
            VALUES (?, ?, ?)
            ON CONFLICT(series_key, bucket_start) DO UPDATE SET value = excluded.value
            """,
            (series_key, bucket_start, value),
        )
        self._conn.commit()

    def values_between(
        self,
        *,
        provider: str,
        project_id: str,
        metric: str,
        start: str,
        end: str,
    ) -> list[float]:
        prefix = _like(f"{provider}|{project_id}|") + "%"
        suffix = "%|" + _like(metric)
        rows = self._conn.execute(
            """
            SELECT value FROM observations
            WHERE series_key LIKE ? ESCAPE '\\'
              AND series_key LIKE ? ESCAPE '\\'
              AND bucket_start >= ? AND bucket_start < ?
            """,
            (prefix, suffix, start, end),
        ).fetchall()
        return [float(row["value"]) for row in rows]

    def metric_rows(self, metric: str, *, start: str, end: str) -> list[tuple[str, str, float]]:
        """Return ``(series_key, bucket_start, value)`` for one metric in ``[start, end)``."""

        suffix = "%|" + _like(metric)
        rows = self._conn.execute(
            """
            SELECT series_key, bucket_start, value FROM observations
            WHERE series_key LIKE ? ESCAPE '\\'
              AND bucket_start >= ? AND bucket_start < ?
            ORDER BY series_key ASC, bucket_start ASC
            """,
            (suffix, start, end),
        ).fetchall()
        return [(str(row["series_key"]), str(row["bucket_start"]), float(row["value"])) for row in rows]

    def count_distinct_buckets(self, provider: str) -> int:
        prefix = _like(provider) + "|%"
        row = self._conn.execute(
            """
            SELECT COUNT(DISTINCT bucket_start) AS n
            FROM observations
            WHERE series_key LIKE ? ESCAPE '\\'
            """,
            (prefix,),
        ).fetchone()
        if row is None:
            return 0
        return int(row["n"])

    def seen(self, provider: str, kind: str, value: str) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM seen WHERE provider = ? AND kind = ? AND value = ?",
            (provider, kind, value),
        ).fetchone()
        return row is not None

    def remember_seen(self, provider: str, kind: str, value: str, when: datetime) -> None:
        self._conn.execute(
            """
            INSERT OR IGNORE INTO seen (provider, kind, value, first_seen)
            VALUES (?, ?, ?, ?)
            """,
            (provider, kind, value, utc_stamp(when)),
        )
        self._conn.commit()

    def remember_alert(self, alert: Alert) -> bool:
        """Return True when this fingerprint is new."""
        fingerprint = alert.fingerprint()
        payload = json.dumps(
            {
                "kind": alert.kind,
                "severity": alert.severity,
                "message": alert.message,
                "provider": alert.provider,
                "key_id": alert.key_id,
                "value": alert.value,
            }
        )
        cursor = self._conn.execute(
            """
            INSERT OR IGNORE INTO alerts (fingerprint, created_at, payload)
            VALUES (?, ?, ?)
            """,
            (fingerprint, _now(), payload),
        )
        self._conn.commit()
        return cursor.rowcount == 1

    def recent_live_actions(self, *, since: str) -> list[tuple[str, str, str, str]]:
        rows = self._conn.execute(
            """
            SELECT provider, target, action, created_at FROM enforce_log
            WHERE executed = 1 AND created_at >= ?
            ORDER BY created_at ASC
            """,
            (since,),
        ).fetchall()
        return [(str(row["provider"]), str(row["target"]), str(row["action"]), str(row["created_at"])) for row in rows]

    def log_action(self, action: PlannedAction, *, when: datetime | None = None) -> None:
        stamp = utc_stamp(when) if when is not None else _now()
        self._conn.execute(
            """
            INSERT INTO enforce_log (
                created_at, provider, target, action, dry_run, executed, undo_hint, detail
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                stamp,
                action.provider,
                action.target,
                action.action,
                1 if action.dry_run else 0,
                1 if action.executed else 0,
                action.undo_hint,
                action.detail,
            ),
        )
        self._conn.commit()
