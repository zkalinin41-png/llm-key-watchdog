"""Terminal report."""

from __future__ import annotations

from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from llm_key_watchdog.models import CheckReport


def render(console: Console, report: CheckReport) -> None:
    if report.synthetic:
        console.print(
            Panel(
                Text(
                    "SYNTHETIC DATA. No provider, notifier, or kill-switch call is made.",
                    style="bold yellow",
                ),
                title="llm-key-watchdog demo",
                border_style="yellow",
            )
        )
    else:
        names = ", ".join(report.providers) if report.providers else "none"
        console.print(f"llm-key-watchdog check  providers: {names}  samples: {report.sample_count}")

    if report.errors:
        for error in report.errors:
            console.print(f"[red]error:[/red] {error}")
    for warning in report.warnings:
        console.print(f"[yellow]warning:[/yellow] {warning}")

    if not report.alerts:
        console.print("No new alerts.")
    else:
        table = Table(title="Alerts", show_lines=False)
        table.add_column("Severity")
        table.add_column("Kind")
        table.add_column("Where")
        table.add_column("Detail")
        for alert in report.alerts:
            where = " ".join(
                part
                for part in (
                    alert.provider,
                    alert.project_id,
                    alert.key_id,
                    alert.model,
                    alert.region,
                )
                if part
            )
            table.add_row(alert.severity.upper(), alert.kind, where, alert.message)
        console.print(table)

    if report.enforce_mode == "off":
        console.print("Kill switch is off. Set enforce.enabled: true and pass --enforce to print a dry-run.")
        return

    live = report.enforce_mode == "live"
    title = "Kill switch LIVE" if live else "Kill switch DRY RUN"
    style = "red" if live else "cyan"
    if not report.actions:
        console.print(Panel("No allowlisted action matched these alerts.", title=title, border_style=style))
        return
    lines: list[str] = []
    for action in report.actions:
        if action.executed:
            state = "SENT"
        elif action.dry_run:
            state = "DRY RUN, not sent"
        else:
            state = "NOT SENT"
        lines.append(f"{state}  {action.action}")
        lines.append(f"  call: {action.call}")
        lines.append(f"  undo: {action.undo_hint}")
        if action.skipped_reason:
            lines.append(f"  skipped: {action.skipped_reason}")
        if action.detail:
            lines.append(f"  note: {action.detail}")
    console.print(Panel("\n".join(lines), title=title, border_style=style))
