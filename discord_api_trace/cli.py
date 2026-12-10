"""Command-line interface for Discord API Trace."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.table import Table

from . import __version__
from .state import StateStore
from .tracker import scan

console = Console()


def default_data_dir() -> Path:
    override = os.environ.get("DISCORD_API_TRACE_DATA")
    if override:
        return Path(override).expanduser()
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "discord-api-trace"
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "discord-api-trace"


def _render_events(events: list[dict[str, Any]]) -> None:
    table = Table(title="Discord API changes", show_lines=False)
    table.add_column("Date", style="cyan", no_wrap=True)
    table.add_column("Source", style="magenta")
    table.add_column("Change", overflow="fold")
    for event in events:
        date = event.get("date_label") or event.get("published_at") or "—"
        table.add_row(str(date), str(event.get("source_label", "Unknown")), str(event.get("title", "Untitled")))
    console.print(table)
    for event in events:
        description = event.get("description")
        if description:
            console.print(f"[dim]{description}[/dim]")
        if event.get("url"):
            console.print(f"[blue underline]{event['url']}[/blue underline]")


def cmd_scan(args: argparse.Namespace) -> int:
    result = scan(args.data_dir)
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        if result["initial_baseline"]:
            console.print("[green]Baseline saved.[/green] Discord's current changelog and recent repository heads were recorded; future scans report changes after this point.")
        elif result["new_events"]:
            _render_events(result["new_events"])
        else:
            console.print("[green]No new Discord API changes detected.[/green]")
        console.print(f"Sources checked: {result['sources_checked']} | Last scan: {result['timestamp'] or 'not recorded'}")
        for warning in result["warnings"]:
            console.print(f"[yellow]Warning:[/yellow] {warning}")
        for error in result["errors"]:
            console.print(f"[red]Error:[/red] {error}")
    return 1 if result["errors"] and result["sources_checked"] == 0 else 0


def cmd_status(args: argparse.Namespace) -> int:
    state = StateStore(args.data_dir / "state.json").load()
    console.print(f"Discord API Trace v{__version__}")
    console.print(f"Baseline initialized: {'yes' if state.get('initialized') else 'no'}")
    console.print(f"Last scan: {state.get('last_scan_at') or 'never'}")
    console.print(f"Stored events: {len(state.get('events', []))}")
    for source, head in state.get("heads", {}).items():
        console.print(f"{source}: {head}")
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
    if args.interval < 60:
        console.print("[red]The watch interval must be at least 60 seconds.[/red]")
        return 2
    console.print(f"Watching Discord sources every {args.interval} seconds. Press Ctrl+C to stop.")
    try:
        while True:
            cmd_scan(argparse.Namespace(data_dir=args.data_dir, json=False))
            time.sleep(args.interval)
    except KeyboardInterrupt:
        console.print("\nWatch stopped.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="discord-api-trace",
        description="Track public Discord API changelog and official documentation/spec changes.",
    )
    parser.add_argument("--version", action="version", version=f"discord-api-trace {__version__}")
    parser.add_argument("--data-dir", type=Path, default=default_data_dir(), help="Directory for local scan state")
    subparsers = parser.add_subparsers(dest="command", required=True)

    scan_parser = subparsers.add_parser("scan", help="Fetch sources and report changes since the previous scan")
    scan_parser.add_argument("--json", action="store_true", help="Print the result as JSON")
    scan_parser.set_defaults(func=cmd_scan)

    watch_parser = subparsers.add_parser("watch", help="Repeat scans at a fixed interval")
    watch_parser.add_argument("--interval", type=int, default=3600, help="Polling interval in seconds (minimum 60)")
    watch_parser.set_defaults(func=cmd_watch)

    status_parser = subparsers.add_parser("status", help="Show tracker state and source heads")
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
    try:
        return int(args.func(args))
    except (OSError, ValueError) as exc:
        console.print(f"[red]Fatal error:[/red] {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
