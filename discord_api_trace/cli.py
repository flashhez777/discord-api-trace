"""Command-line interface for Discord API Trace."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.table import Table

from . import __version__
from .logging_config import configure_logging
from .state import StateStore
from .tracker import scan

console = Console()
logger = logging.getLogger("discord_api_trace.cli")


def default_data_dir() -> Path:
    override = os.environ.get("DISCORD_API_TRACE_DATA")
    if override:
        return Path(override).expanduser()
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "discord-api-trace"
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "discord-api-trace"


def minimum_watch_interval() -> int:
    """Stay inside the unauthenticated GitHub budget unless a token is configured."""
    return 60 if os.environ.get("GITHUB_TOKEN") else 300


def _event_date(event: dict[str, Any]) -> str:
    return str(
        event.get("date_label")
        or event.get("published_at")
        or event.get("detected_at")
        or "—"
    )


def _render_events(events: list[dict[str, Any]]) -> None:
    table = Table(title="Discord API changes", show_lines=False)
    table.add_column("Detected", style="cyan", no_wrap=True)
    table.add_column("Impact", style="yellow", no_wrap=True)
    table.add_column("Source", style="magenta")
    table.add_column("Change", overflow="fold")
    for event in events:
        impact = str(event.get("impact") or event.get("status") or event.get("type") or "change")
        table.add_row(
            _event_date(event),
            impact,
            str(event.get("source_label", "Unknown")),
            str(event.get("title", "Untitled change")),
        )
    console.print(table)
    for event in events:
        if event.get("description"):
            console.print(f"[dim]{event['description']}[/dim]")
        if event.get("url"):
            console.print(f"[blue underline]{event['url']}[/blue underline]")


def cmd_scan(args: argparse.Namespace) -> int:
    result = scan(args.data_dir)
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        if result["initial_baseline"]:
            console.print(
                "[green]Baseline saved.[/green] Discord's changelog, documentation history, "
                "and stable/preview API specification snapshots were recorded."
            )
        elif result["new_events"]:
            _render_events(result["new_events"])
        else:
            console.print("[green]No new Discord API changes detected.[/green]")
        console.print(
            f"Sources checked: {result['sources_checked']} | "
            f"Last successful scan: {result['timestamp'] or 'not recorded'}"
        )
        if result.get("spec_snapshots"):
            for source, counts in sorted(result["spec_snapshots"].items()):
                console.print(
                    f"  {source}: {counts['operations']} operations, "
                    f"{counts['components']} components"
                )
        for warning in result["warnings"]:
            console.print(f"[yellow]Warning:[/yellow] {warning}")
        for error in result["errors"]:
            console.print(f"[red]Error:[/red] {error}")
    if result["errors"]:
        logger.warning("Scan completed with source errors")
        return 1
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    state = StateStore(args.data_dir / "state.json").load()
    console.print(f"Discord API Trace v{__version__}")
    console.print(f"Baseline initialized: {'yes' if state.get('initialized') else 'no'}")
    console.print(f"Last attempt: {state.get('last_attempt_at') or 'never'}")
    console.print(f"Last successful scan: {state.get('last_scan_at') or 'never'}")
    console.print(f"Stored events: {len(state.get('events', []))}")
    for source, health in sorted(state.get("source_health", {}).items()):
        status = health.get("status", "unknown")
        last_success = health.get("last_success_at", "never")
        console.print(f"{source}: {status} | last success: {last_success}")
        if health.get("message"):
            console.print(f"  [dim]{health['message']}[/dim]")
    for source, head in sorted(state.get("heads", {}).items()):
        console.print(f"{source} head: {head}")
    for source, snapshot in sorted(state.get("spec_snapshots", {}).items()):
        operations = len(snapshot.get("operations", {}))
        components = sum(len(items) for items in snapshot.get("components", {}).values())
        console.print(f"{source}: {operations} operations | {components} components")
    return 0


def cmd_history(args: argparse.Namespace) -> int:
    state = StateStore(args.data_dir / "state.json").load()
    events = state.get("events", [])[: args.limit]
    if args.json:
        print(json.dumps(events, indent=2, ensure_ascii=False))
    elif events:
        _render_events(events)
    else:
        console.print("No change events stored yet. Run the scan command first.")
    return 0


def cmd_watch(args: argparse.Namespace) -> int:
    minimum = minimum_watch_interval()
    if args.interval < minimum:
        console.print(
            f"[red]The watch interval must be at least {minimum} seconds "
            f"({'1 minute with GITHUB_TOKEN' if minimum == 60 else '5 minutes without GITHUB_TOKEN'}).[/red]"
        )
        return 2
    console.print(
        f"Watching Discord sources every {args.interval} seconds. "
        "Press Ctrl+C to stop."
    )
    try:
        while True:
            cmd_scan(argparse.Namespace(data_dir=args.data_dir, json=False))
            logger.info("Next scan in %d seconds", args.interval)
            time.sleep(args.interval)
    except KeyboardInterrupt:
        console.print("\nWatch stopped.")
        logger.info("Watch stopped by user")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="discord-api-trace",
        description=(
            "Monitor Discord's public changelog, developer documentation, "
            "and stable/preview OpenAPI definitions."
        ),
    )
    parser.add_argument("--version", action="version", version=f"discord-api-trace {__version__}")
    parser.add_argument("--data-dir", type=Path, default=default_data_dir(), help="Directory for local scan state")
    parser.add_argument(
        "--log-level",
        choices=("DEBUG", "INFO", "WARNING", "ERROR"),
        default="INFO",
        help="Logging verbosity (default: INFO)",
    )
    parser.add_argument("--log-file", type=Path, help="Override the rotating monitor log path")
    parser.add_argument("--no-log-file", action="store_true", help="Disable persistent file logging")
    parser.add_argument("--json-logs", action="store_true", help="Write structured JSON log records")
    subparsers = parser.add_subparsers(dest="command", required=True)

    scan_parser = subparsers.add_parser("scan", help="Fetch sources and report changes since the previous scan")
    scan_parser.add_argument("--json", action="store_true", help="Print the result as JSON")
    scan_parser.set_defaults(func=cmd_scan)

    watch_parser = subparsers.add_parser(
        "watch",
        help="Repeat scans (minimum 300 seconds without a GitHub token, 60 with a token)",
    )
    watch_parser.add_argument("--interval", type=int, default=3600, help="Polling interval in seconds")
    watch_parser.set_defaults(func=cmd_watch)

    status_parser = subparsers.add_parser("status", help="Show tracker state and source health")
    status_parser.set_defaults(func=cmd_status)

    history_parser = subparsers.add_parser("history", help="Show previously detected changes")
    history_parser.add_argument("--limit", type=int, default=25, help="Maximum number of events to show")
    history_parser.add_argument("--json", action="store_true", help="Print events as JSON")
    history_parser.set_defaults(func=cmd_history)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if getattr(args, "limit", 1) < 1:
        parser.error("--limit must be at least 1")
    args.data_dir = args.data_dir.expanduser()
    log_file = None if args.no_log_file else (args.log_file or args.data_dir / "logs" / "monitor.log")
    try:
        configure_logging(level=args.log_level, log_file=log_file, json_logs=args.json_logs)
        logger.debug("Using data directory: %s", args.data_dir)
        logger.debug("Persistent log file: %s", log_file or "disabled")
        logger.debug("GitHub token configured: %s", bool(os.environ.get("GITHUB_TOKEN")))
        return int(args.func(args))
    except (OSError, ValueError) as exc:
        console.print(f"[red]Fatal error:[/red] {exc}")
        logger.exception("Fatal CLI error")
        return 1


if __name__ == "__main__":
    sys.exit(main())
