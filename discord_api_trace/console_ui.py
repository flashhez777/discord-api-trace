"""Interactive terminal home screen for Discord API Trace."""
from __future__ import annotations
from collections.abc import Callable, Sequence
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.prompt import Prompt
from rich.table import Table

console = Console()
MENU: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "1": ("LIVE MONITORING", "Live service dashboard · 30-second refresh", ("watch",)),
    "2": ("LIVE MONITORING", "Collect one Discord service telemetry sample", ("trace",)),
    "3": ("NETWORK DIAGNOSTICS", "Full DNS, ICMP, TCP, UDP, TLS, HTTP/2/3 and WebSocket matrix", ("netdiag",)),
    "4": ("NETWORK DIAGNOSTICS", "Continuous edge RTT · ICMP with labelled TCP fallback", ("ping", "--target", "all")),
    "5": ("DISCORD API EXPLORER", "API coverage summary · stable and preview", ("api", "summary")),
    "6": ("DISCORD API EXPLORER", "Browse REST operations and routes", ("api", "routes")),
    "7": ("DISCORD API EXPLORER", "Browse Gateway events, intents and opcodes", ("api", "gateway", "--section", "all")),
    "8": ("DISCORD API EXPLORER", "Browse reusable API schemas and components", ("api", "schemas")),
    "9": ("DISCORD API EXPLORER", "Browse all indexed Discord developer documentation", ("api", "docs")),
    "10": ("CHANGE TRACKING", "Scan changelog, documentation commits and OpenAPI changes", ("scan",)),
    "11": ("HISTORY", "Detected incidents, maintenance, service changes and API events", ("history",)),
    "12": ("SYSTEM", "Check Python runtime, DNS, proxy and local storage", ("doctor",)),
    "13": ("SYSTEM", "Export local and remote-vantage Prometheus metrics", ("metrics",)),
    "14": ("MULTI-VANTAGE", "Show remote node latency and availability", ("vantages",)),
    "15": ("GITHUB", "Run optional GitHub App community authorization", ("auth",)),
    "16": ("CHANGE TRACKING", "Inspect outbound HTTP request traces, retries and correlation IDs", ("traces",)),
    "17": ("DISCORD API OBSERVATORY", "Classify documented REST operations by safe probe eligibility", ("api", "endpoints", "--show-all")),
    "18": ("DISCORD API OBSERVATORY", "Run one read-only public API observation and detect OpenAPI drift", ("api", "observe")),
    "19": ("DISCORD API OBSERVATORY", "Review historical API observations and contract drift", ("api", "history")),
}

def _render_home() -> None:
    console.clear()
    console.print(Panel.fit(
        "[bold bright_white]DISCORD API TRACE[/bold bright_white]\n"
        "[bright_blue]NETWORK MONITORING  ·  API OBSERVATORY  ·  CHANGE INTELLIGENCE[/bright_blue]\n"
        "[dim]One terminal workspace for Discord's documented public API and network telemetry[/dim]",
        border_style="bright_blue", padding=(1, 3),
    ))
    table = Table(box=box.ROUNDED, expand=True, header_style="bold bright_white", show_header=True)
    table.add_column("#", style="bold bright_blue", justify="right", width=4)
    table.add_column("WORKSPACE", style="cyan", no_wrap=True)
    table.add_column("ACTION", overflow="fold")
    previous = None
    for key, (group, description, _command) in MENU.items():
        table.add_row(key, group if group != previous else "", description)
        previous = group
    table.add_row("0", "[bold red]EXIT[/bold red]", "Close Discord API Trace")
    console.print(table)
    console.print("[dim]Tip: use 'discord-api-trace --help' for scripting and automation commands.[/dim]")

def run_console_ui(dispatch: Callable[[Sequence[str]], int]) -> int:
    """Render the interactive home screen and dispatch selected CLI workflows."""
    while True:
        _render_home()
        try:
            choice = Prompt.ask(
                "[bold bright_blue]Select workspace[/bold bright_blue]",
                choices=[*MENU, "0"], default="0", show_choices=True,
            )
        except (EOFError, KeyboardInterrupt):
            console.print("\n[dim]Discord API Trace closed.[/dim]")
            return 0
        if choice == "0":
            console.print("[dim]Discord API Trace closed.[/dim]")
            return 0
        group, description, command = MENU[choice]
        console.print(Panel.fit(f"[bold]{group}[/bold]\n{description}", border_style="cyan"))
        try:
            result = int(dispatch(command))
        except KeyboardInterrupt:
            result = 130
        except Exception as exc:
            console.print(f"[red]Command failed:[/red] {type(exc).__name__}: {exc}")
            result = 1
        if result == 0:
            console.print("[green]Completed successfully.[/green]")
        else:
            console.print(f"[yellow]Command finished with exit code {result}.[/yellow]")
        try:
            Prompt.ask("Press Enter to return to the main menu", default="")
        except (EOFError, KeyboardInterrupt):
            return 0
