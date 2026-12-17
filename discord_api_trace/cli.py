"""Command-line interface for Discord live telemetry and API change tracking."""

from __future__ import annotations

import argparse
import ctypes
import json
import logging
import math
import os
import platform
import sqlite3
import sys
import tempfile
import time
import webbrowser
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from statistics import mean, median
from urllib.parse import urlsplit
from urllib.request import getproxies, proxy_bypass
from pathlib import Path
from typing import Any

import httpx

from rich import box
from rich.console import Console, Group
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from . import __version__
from .logging_config import configure_logging
from .github_auth import (
    GitHubAuthError,
    check_community_status,
    poll_for_access_token,
    request_device_authorization,
)
from .metrics import render_prometheus, render_vantage_prometheus
from .network import probe_icmp_echo, probe_tcp_connect
from .diagnostics import run_network_diagnostics
from .state import StateStore
from .tls import create_verified_ssl_context
from .telemetry import (
    _gateway_uri,
    collect_telemetry,
    resolve_host,
    summarize_history,
    tls_trust_configuration_summary,
)
from .tracker import scan
from .vantage import (
    VantageHTTPServer,
    VantageStore,
    VantageUploadError,
    build_collector_handler,
    load_agent_keys,
    send_measurement,
    validate_agent_config,
)

console = Console()
stderr_console = Console(stderr=True)
logger = logging.getLogger("discord_api_trace.cli")
_CONSOLE_ICON_HANDLE: Any | None = None


def _send_windows_icon_messages(user32: Any, window: Any, icon_handle: Any) -> None:
    """Send WM_SETICON using pointer-sized WPARAM/LPARAM values on 32/64-bit Windows."""
    from ctypes import wintypes

    send_message = user32.SendMessageW
    send_message.argtypes = [
        wintypes.HWND,
        wintypes.UINT,
        ctypes.c_size_t,
        ctypes.c_ssize_t,
    ]
    send_message.restype = ctypes.c_ssize_t
    handle_value = getattr(icon_handle, "value", icon_handle)
    if handle_value is None:
        return
    handle_value = int(handle_value)
    pointer_bits = ctypes.sizeof(ctypes.c_void_p) * 8
    if handle_value >= (1 << (pointer_bits - 1)):
        handle_value -= 1 << pointer_bits
    send_message(window, 0x0080, ctypes.c_size_t(0), ctypes.c_ssize_t(handle_value))
    send_message(window, 0x0080, ctypes.c_size_t(1), ctypes.c_ssize_t(handle_value))


def _apply_windows_console_icon() -> None:
    """Apply the packaged Discord ICO to classic Windows console windows."""
    global _CONSOLE_ICON_HANDLE
    if sys.platform != "win32" or _CONSOLE_ICON_HANDLE is not None:
        return
    icon_path = Path(__file__).resolve().parent / "assets" / "discord.ico"
    if not icon_path.is_file():
        return
    try:
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        user32.LoadImageW.argtypes = [
            wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT,
            ctypes.c_int, ctypes.c_int, wintypes.UINT,
        ]
        user32.LoadImageW.restype = wintypes.HANDLE
        kernel32.GetConsoleWindow.restype = wintypes.HWND
        handle = user32.LoadImageW(None, str(icon_path), 1, 0, 0, 0x0010)
        window = kernel32.GetConsoleWindow()
        if handle and window:
            _send_windows_icon_messages(user32, window, handle)
            _CONSOLE_ICON_HANDLE = handle
    except (AttributeError, OSError, OverflowError, TypeError, ValueError):
        logger.debug("Could not apply the packaged Windows console icon", exc_info=True)


PING_TARGETS = {
    "gateway": "gateway.discord.gg",
    "api": "discord.com",
    "web": "discord.com",
    "cdn": "cdn.discordapp.com",
    "media": "media.discordapp.net",
    "invites": "discord.gg",
    "status": "discordstatus.com",
    "docs": "docs.discord.com",
}


def default_data_dir() -> Path:
    override = os.environ.get("DISCORD_API_TRACE_DATA")
    if override:
        return Path(override).expanduser()
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "discord-api-trace"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "discord-api-trace"
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "discord-api-trace"


def minimum_watch_interval() -> int:
    """Keep live checks responsive without creating excessive repeat traffic."""
    return 15


def watch_sleep_duration(interval: int, elapsed: float) -> float:
    """Return the remaining delay needed to keep start-to-start cadence."""
    return max(0.0, float(interval) - max(0.0, float(elapsed)))


def _event_date(event: dict[str, Any]) -> str:
    return str(
        event.get("date_label")
        or event.get("published_at")
        or event.get("detected_at")
        or "—"
    )


def _render_events(events: list[dict[str, Any]]) -> None:
    table = Table(title="Discord detected events", show_lines=False)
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


def _latency(value: Any) -> str:
    return f"{float(value):.2f} ms" if isinstance(value, (int, float)) else "—"


def _render_telemetry(result: dict[str, Any], *, footer: str | None = None) -> None:
    """Render a compact, branded live status dashboard."""
    overall = str(result.get("overall", "unknown")).casefold()
    state_styles = {
        "operational": "bold green", "up": "bold green",
        "degraded": "bold yellow", "outage": "bold red", "down": "bold red",
        "unknown": "dim", "cached": "cyan",
    }
    overall_style = state_styles.get(overall, "bold yellow")
    probes = result.get("probes") or []
    table = Table(
        box=box.SIMPLE_HEAVY, show_header=True, header_style="bold bright_white",
        expand=True, pad_edge=False,
    )
    table.add_column("SERVICE", style="white", min_width=22)
    table.add_column("STATE", min_width=11, no_wrap=True)
    table.add_column("HTTP", justify="right", min_width=6)
    table.add_column("RESPONSE", justify="right", min_width=11)
    table.add_column("TCP", justify="right", min_width=10)
    table.add_column("WS RTT", justify="right", min_width=10)
    table.add_column("DNS", justify="right", min_width=6)
    table.add_column("TLS", min_width=8, no_wrap=True)

    for probe in probes:
        probe_state = str(probe.get("status", "unknown")).casefold()
        state_style = state_styles.get(probe_state, "dim")
        dns = probe.get("dns") or {}
        tls = probe.get("tls") or {}
        tls_text = str(tls.get("version") or "—")
        if tls.get("days_remaining") is not None:
            tls_text += f" · {tls['days_remaining']}d"
        tcp = (probe.get("tcp_connect") or {}).get("avg_ms")
        table.add_row(
            str(probe.get("label", probe.get("id", "Unknown"))),
            f"[{state_style}]{probe_state.upper()}[/{state_style}]",
            str(probe.get("http_status") or "—"),
            _latency(probe.get("latency_ms")),
            _latency(tcp),
            _latency(probe.get("ping_rtt_ms")),
            str(len(dns.get("addresses") or [])),
            tls_text,
        )

    stamp = str(result.get("timestamp") or "—").replace("T", " ")
    heading = Text()
    heading.append("DISCORD API TRACE", style="bold white")
    heading.append("  ·  LOCAL NETWORK VANTAGE", style="dim")
    heading.append(f"  ·  {stamp[:19]}", style="dim")
    body: list[Any] = [
        heading,
        Text("Public edge checks · REST API · Gateway · CDN · Statuspage", style="dim"),
        table,
    ]

    status_page = result.get("status_page")
    if status_page:
        summary = status_page.get("status") or {}
        counts = status_page.get("component_counts") or {}
        status_line = Text()
        status_line.append("DISCORD STATUSPAGE  ", style="bold bright_white")
        indicator = str(summary.get("indicator", "unknown")).casefold()
        status_style = (
            "operational" if indicator == "none"
            else "degraded" if indicator in ("minor", "maintenance")
            else "outage" if indicator in ("major", "critical")
            else "unknown"
        )
        status_line.append(
            str(summary.get("description", "Status unavailable")),
            style=state_styles.get(status_style, "dim"),
        )
        status_line.append(
            f"   ·   {counts.get('total', 0)} components"
            f"   ·   {counts.get('regions', 0)} Voice regions"
            f"   ·   {len(status_page.get('incidents', []))} active incidents"
            f"   ·   {len(status_page.get('scheduled_maintenances', []))} maintenances",
            style="dim",
        )
        body.extend([Text(""), status_line])

        groups = status_page.get("groups") or []
        if groups:
            group_line = Text()
            group_line.append("GROUPS  ", style="bold")
            group_line.append("   ".join(
                f"{item.get('name', 'Unknown')}: {str(item.get('status', 'unknown')).replace('_', ' ')}"
                for item in groups
            ), style="dim")
            body.append(group_line)

    history = result.get("status_history") or {}
    if history:
        history_line = Text()
        history_line.append("INCIDENT ARCHIVE  ", style="bold")
        history_line.append(
            f"{len(history.get('incidents', []))} incidents · "
            f"{len(history.get('maintenances', []))} maintenance records",
            style="white",
        )
        history_line.append(
            f" · last success {history.get('last_fetched_at') or 'not yet'}",
            style="dim",
        )
        history_line.append(" · cached" if history.get("cached") else " · refreshed", style="cyan")
        body.extend([Text(""), history_line])
        if history.get("error"):
            body.append(Text(
                f"History refresh issue (previous archive retained): {history['error']}",
                style="yellow",
                overflow="fold",
            ))

    panel = Panel(
        Group(*body),
        title=f"[bold bright_blue]DISCORD SERVICE MONITOR · {overall.upper()}[/bold bright_blue]",
        subtitle=f"[dim]v{__version__} · {result.get('vantage', 'local')}[/dim]",
        border_style=overall_style, box=box.ROUNDED, padding=(1, 2), expand=True,
    )
    console.print(panel)

    incidents = (status_page or {}).get("incidents") or []
    if incidents:
        incident_table = Table(
            title="ACTIVE DISCORD INCIDENTS", box=box.SIMPLE, show_header=True,
            header_style="bold yellow", expand=True,
        )
        incident_table.add_column("INCIDENT", overflow="fold")
        incident_table.add_column("STATUS", no_wrap=True)
        incident_table.add_column("IMPACT", no_wrap=True)
        for incident in incidents[:5]:
            incident_table.add_row(
                str(incident.get("name", "Untitled")),
                str(incident.get("status", "unknown")),
                str(incident.get("impact", "none")),
            )
        console.print(incident_table)

    for incident in history.get("incidents", [])[:3]:
        console.print(
            f"[dim]History[/dim] {incident.get('name')} · "
            f"{incident.get('status')} · {incident.get('updated_at') or 'date unknown'}"
        )
    for item in history.get("maintenances", [])[:2]:
        console.print(
            f"[dim]Maintenance history[/dim] {item.get('name')} · "
            f"{item.get('status')} · {item.get('updated_at') or 'date unknown'}"
        )

    if result.get("new_events"):
        _render_events(result["new_events"])

    non_history_errors = [
        error for error in result.get("errors", [])
        if error.get("category") != "status-history"
    ]
    for error in non_history_errors:
        console.print(
            f"[red]{error.get('label', error.get('id', 'Probe'))}:[/red] "
            f"{error.get('error') or 'check failed'}"
        )
    if footer:
        console.print(Text(footer, style="dim"))


def cmd_trace(args: argparse.Namespace) -> int:
    result = collect_telemetry(str(args.data_dir))
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        _render_telemetry(result)
        console.print(f"Sample time: {result['timestamp']} | Vantage: {result['vantage']}")
    return 1 if result.get("overall") in ("outage", "degraded", "unknown") else 0


def cmd_scan(args: argparse.Namespace) -> int:
    """Run the separate changelog/documentation/OpenAPI change scanner."""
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
            console.print("[green]No new Discord API publication/specification changes detected.[/green]")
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
        logger.warning("Publication/specification scan completed with source errors")
        return 1
    return 0


def cmd_watch(args: argparse.Namespace) -> int:
    minimum = minimum_watch_interval()
    json_output = bool(getattr(args, "json", False))
    if args.interval < minimum:
        target_console = stderr_console if json_output else console
        target_console.print(
            f"[red]The live telemetry interval must be at least {minimum} seconds.[/red]"
        )
        return 2
    try:
        while True:
            cycle_started = time.perf_counter()
            result = collect_telemetry(str(args.data_dir))
            elapsed = time.perf_counter() - cycle_started
            remaining = watch_sleep_duration(args.interval, elapsed)
            if json_output:
                print(json.dumps(result, ensure_ascii=False, separators=(",", ":")), flush=True)
            else:
                if console.is_terminal:
                    console.clear()
                updated = datetime.now().astimezone().strftime("%H:%M:%S")
                _render_telemetry(
                    result,
                    footer=(
                        f"Updated {updated} · refresh {args.interval}s · "
                        f"sample {elapsed:.1f}s · Ctrl+C to exit"
                    ),
                )
            if remaining > 0:
                time.sleep(remaining)
    except KeyboardInterrupt:
        # The watch command is intentionally quiet on stderr and on shutdown.
        return 0


def _rolling_ping_stats(history: deque[float | None]) -> dict[str, Any]:
    attempts = list(history)
    values = [value for value in attempts if isinstance(value, (int, float))]
    differences = [
        abs(current - previous)
        for previous, current in zip(attempts, attempts[1:])
        if isinstance(previous, (int, float)) and isinstance(current, (int, float))
    ]
    total = len(attempts)
    return {
        "samples": total,
        "successes": len(values),
        "failures": total - len(values),
        "packet_loss_pct": round((total - len(values)) / total * 100, 2) if total else None,
        "min_ms": round(min(values), 2) if values else None,
        "avg_ms": round(mean(values), 2) if values else None,
        "median_ms": round(median(values), 2) if values else None,
        "max_ms": round(max(values), 2) if values else None,
        "jitter_ms": round(mean(differences), 2) if differences else (0.0 if values else None),
    }


def _ping_target_hosts(target: str, data_dir: Path) -> dict[str, str]:
    targets = dict(PING_TARGETS)
    if target in ("gateway", "all"):
        try:
            state = StateStore(data_dir / "state.json").load()
            cached_url = state.get("gateway_url")
            if isinstance(cached_url, str):
                try:
                    validated_url = _gateway_uri(cached_url)
                    host = urlsplit(validated_url).hostname
                    if host:
                        targets["gateway"] = host
                except ValueError:
                    logger.warning("Ignoring invalid cached Gateway URL in ping target selection")
        except (OSError, ValueError):
            logger.debug("Could not read cached Gateway URL; using the documented public host")

    if target == "all":
        # The REST API and Web probes share discord.com; sample that edge once.
        return {label: host for label, host in targets.items() if label != "api"}
    return {target: targets[target]}


def cmd_ping(args: argparse.Namespace) -> int:
    """Continuously sample ICMP Echo RTT with an explicitly labelled TCP fallback."""
    if not math.isfinite(args.interval) or args.interval < 0.25:
        stderr_console.print("[red]Ping interval must be finite and at least 0.25 seconds.[/red]")
        return 2
    if args.count < 0:
        stderr_console.print("[red]Ping count cannot be negative.[/red]")
        return 2
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        stderr_console.print("[red]TCP connect timeout must be finite and positive.[/red]")
        return 2

    targets = _ping_target_hosts(args.target, args.data_dir)
    histories: dict[str, deque[float | None]] = defaultdict(lambda: deque(maxlen=60))
    sequence = 0
    observed_samples = 0
    successful_samples = 0
    failed_samples = 0
    upload_failures = 0
    agent_config = getattr(args, "agent_config", None)
    if not args.json:
        stderr_console.print(
            f"Live ping · {args.target} · every {args.interval:g}s · "
            + (
                "ICMP Echo first; transparent TCP/443 fallback"
                if args.mode == "auto"
                else "direct ICMP Echo"
                if args.mode == "icmp"
                else "direct TCP/443 (not ICMP)"
            )
            + ". Press Ctrl+C to stop."
        )

    try:
        while args.count == 0 or sequence < args.count:
            cycle_started = time.perf_counter()
            sequence += 1

            def sample_one(item: tuple[str, str]) -> tuple[str, str, dict[str, Any], float | None, list[str], float, str | None, dict[str, Any] | None]:
                label, host = item
                addresses, dns_ms, dns_error = resolve_host(host)
                icmp_result: dict[str, Any] | None = None

                if args.mode in ("auto", "icmp"):
                    icmp_result = probe_icmp_echo(
                        host,
                        addresses=addresses,
                        samples=1,
                        timeout=args.timeout,
                    )
                    if icmp_result.get("status") == "up" or args.mode == "icmp":
                        result = icmp_result
                    else:
                        tcp_result = probe_tcp_connect(
                            host,
                            addresses=addresses,
                            port=443,
                            samples=1,
                            timeout=args.timeout,
                        )
                        result = {
                            **tcp_result,
                            "icmp_fallback_reason": (
                                icmp_result.get("error")
                                or "ICMP Echo received no reply"
                            ),
                        }
                else:
                    result = probe_tcp_connect(
                        host,
                        addresses=addresses,
                        port=443,
                        samples=1,
                        timeout=args.timeout,
                    )

                rtt = result.get("avg_ms") if result.get("successes", 0) else None
                return label, host, result, rtt, addresses, dns_ms, dns_error, icmp_result

            entries = list(targets.items())
            with ThreadPoolExecutor(
                max_workers=max(1, len(entries)),
                thread_name_prefix="discord-live-ping",
            ) as pool:
                results = list(pool.map(sample_one, entries))

            for label, host, result, rtt, addresses, dns_ms, dns_error, icmp_result in results:
                observed_samples += 1
                successful_samples += 1 if rtt is not None else 0
                failed_samples += 1 if rtt is None else 0
                # A DNS miss is not a TCP packet-loss sample. Only append when
                # a socket attempt was actually made; a failed connection is
                # represented by None and counts toward the rolling loss.
                transport = str(result.get("transport", "direct_tcp_connect"))
                history_key = f"{label}:{transport}"
                if result.get("attempts", 0) > 0:
                    histories[history_key].append(float(rtt) if rtt is not None else None)
                rolling = _rolling_ping_stats(histories[history_key])
                loss_value = rolling["packet_loss_pct"]
                loss_text = f"{loss_value:.1f}%" if isinstance(loss_value, (int, float)) else "n/a"
                record = {
                    "timestamp": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                    "sequence": sequence,
                    "target": label,
                    "host": host,
                    "port": 443 if transport == "direct_tcp_connect" else None,
                    "requested_mode": args.mode,
                    "transport": transport,
                    "measurement_scope": "local_vantage",
                    "status": result.get("status", "unknown"),
                    "rtt_ms": round(float(rtt), 2) if rtt is not None else None,
                    "address": result.get("address"),
                    "addresses_tried": result.get("addresses_tried", []),
                    "fallback_attempts": result.get("fallback_attempts", 0),
                    "fallback_errors": result.get("fallback_errors", []),
                    "sample_packet_loss_pct": result.get("packet_loss_pct"),
                    "icmp": icmp_result if transport != "icmp_echo" else None,
                    "icmp_fallback_reason": result.get("icmp_fallback_reason"),
                    "dns": {
                        "addresses": addresses,
                        "latency_ms": dns_ms,
                        "error": dns_error,
                    },
                    "rolling": rolling,
                    "error": result.get("error"),
                }
                if agent_config:
                    try:
                        accepted = send_measurement(
                            record,
                            collector_url=agent_config["collector_url"],
                            node_id=agent_config["node_id"],
                            region=agent_config.get("region"),
                            secret=agent_config["secret"],
                            timeout=agent_config.get("timeout", 5.0),
                            client=agent_config.get("client"),
                        )
                        record["collector"] = {
                            "status": "accepted",
                            "sample_id": accepted.get("id"),
                        }
                    except (ValueError, VantageUploadError) as exc:
                        upload_failures += 1
                        record["collector"] = {
                            "status": "error",
                            "error": str(exc)[:180],
                        }

                if args.json:
                    print(json.dumps(record, ensure_ascii=False, separators=(",", ":")), flush=True)
                else:
                    console.print(
                        f"[cyan]{label}[/cyan] {host}: "
                        f"{_latency(record['rtt_ms'])} "
                        f"{'ICMP Echo' if transport == 'icmp_echo' else 'TCP connect'} · "
                        f"avg {_latency(rolling['avg_ms'])} · "
                        f"min {_latency(rolling['min_ms'])} · "
                        f"max {_latency(rolling['max_ms'])} · "
                        f"jitter {_latency(rolling['jitter_ms'])} · "
                        f"loss {loss_text} · "
                        f"{record['address'] or 'no address'}"
                    )
                    if agent_config:
                        upload = record["collector"]
                        if upload["status"] == "accepted":
                            console.print(f"  [green]Collector accepted sample #{upload.get('sample_id')}[/green]")
                        else:
                            console.print(f"  [red]Collector upload failed:[/red] {upload['error']}")

            elapsed = time.perf_counter() - cycle_started
            remaining = max(0.0, args.interval - elapsed)
            if args.count == 0 or sequence < args.count:
                if remaining > 0:
                    time.sleep(remaining)
    except KeyboardInterrupt:
        if not args.json:
            console.print("\nLive ping stopped.")
        logger.info("Live ping stopped by user")
        return 1 if upload_failures else 0

    return (
        0
        if observed_samples
        and failed_samples == 0
        and successful_samples == observed_samples
        and upload_failures == 0
        else 1
    )


def cmd_agent(args: argparse.Namespace) -> int:
    """Run local live probes and publish each measured sample to a collector."""
    secret = os.environ.get(args.key_env)
    if not secret:
        stderr_console.print(
            f"[red]Agent key is missing.[/red] Set environment variable {args.key_env} "
            "to this node's unique HMAC secret."
        )
        return 2
    try:
        validate_agent_config(
            collector_url=args.collector_url,
            node_id=args.node_id,
            region=args.region,
            secret=secret,
            timeout=args.upload_timeout,
        )
    except ValueError as exc:
        stderr_console.print(f"[red]Invalid agent configuration:[/red] {exc}")
        return 2
    args.agent_config = {
        "collector_url": args.collector_url,
        "node_id": args.node_id,
        "region": args.region,
        "secret": secret,
        "timeout": args.upload_timeout,
    }
    # Keep one HTTP client alive for the agent process so repeated uploads
    # reuse HTTPS/TCP connections instead of handshaking on every sample.
    with httpx.Client(
        timeout=args.upload_timeout,
        follow_redirects=False,
        trust_env=True,
        verify=create_verified_ssl_context(),
    ) as client:
        args.agent_config["client"] = client
        return cmd_ping(args)


def cmd_collect(args: argparse.Namespace) -> int:
    """Serve the authenticated collector on loopback behind an HTTPS reverse proxy."""
    try:
        keys = load_agent_keys(args.key_file)
        if not 1 <= args.port <= 65535:
            raise ValueError("collector port must be between 1 and 65535")
        if not 1 <= args.max_samples <= 1_000_000:
            raise ValueError("max samples must be between 1 and 1000000")
        store = VantageStore(
            args.data_dir / "vantages.sqlite3",
            max_samples=args.max_samples,
        )
        server = VantageHTTPServer(
            ("127.0.0.1", args.port),
            build_collector_handler(keys, store),
        )
        server.daemon_threads = True
    except (OSError, ValueError, sqlite3.Error) as exc:
        stderr_console.print(f"[red]Cannot start vantage collector:[/red] {exc}")
        return 2

    stderr_console.print(
        f"Multi-vantage collector listening on http://127.0.0.1:{args.port} "
        f"for {len(keys)} configured agent(s). Put an HTTPS reverse proxy in front "
        "before accepting remote agents. Press Ctrl+C to stop."
    )
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        stderr_console.print("\nVantage collector stopped.")
    finally:
        server.server_close()
    return 0


def cmd_vantages(args: argparse.Namespace) -> int:
    """Summarize remote measurements by agent, reported region, target and transport."""
    store = VantageStore(
        args.data_dir / "vantages.sqlite3",
        manage_retention=False,
    )
    summaries = store.summaries(hours=args.hours)
    report = {
        "version": __version__,
        "window_hours": args.hours,
        "region_metadata": "agent_reported_not_geographically_verified",
        "vantages": summaries,
    }
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 0

    if not summaries:
        console.print(f"No remote vantage samples stored in the last {args.hours:g} hour(s).")
        console.print("Run one or more agent nodes and point them at your collector.")
        return 0

    table = Table(title=f"Remote Discord edge measurements · last {args.hours:g} hours")
    table.add_column("Agent", style="cyan")
    table.add_column("Reported region")
    table.add_column("Target")
    table.add_column("Transport")
    table.add_column("Samples", justify="right")
    table.add_column("Availability", justify="right")
    table.add_column("RTT avg / p95", justify="right")
    table.add_column("Packet loss", justify="right")
    table.add_column("Last seen")
    for item in summaries:
        table.add_row(
            item["node_id"],
            item["region"],
            item["target"],
            item["transport"],
            str(item["samples"]),
            f"{item['availability_pct']:.2f}%",
            f"{_latency(item['rtt_avg_ms'])} / {_latency(item['rtt_p95_ms'])}",
            (
                f"{item['packet_loss_pct_avg']:.2f}%"
                if isinstance(item.get("packet_loss_pct_avg"), (int, float))
                else "—"
            ),
            str(item["last_seen"]),
        )
    console.print(table)
    console.print("Region labels are self-reported by agents and are not independently verified.")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    state = StateStore(args.data_dir / "state.json").load()
    latest = state.get("telemetry_latest") or {}
    rollups = summarize_history(state.get("telemetry_history", []), hours=24)
    if args.json:
        print(
            json.dumps(
                {
                    "version": __version__,
                    "last_publication_scan": state.get("last_scan_at"),
                    "last_telemetry_sample": state.get("last_telemetry_at"),
                    "stored_events": len(state.get("events", [])),
                    "telemetry_latest": latest,
                    "status_history": latest.get("status_history", {}),
                    "sample_metrics_24h": rollups,
                },
                indent=2,
                ensure_ascii=False,
            )
        )
        return 0

    console.print(f"Discord API Trace v{__version__}")
    console.print(f"Last publication scan: {state.get('last_scan_at') or 'never'}")
    console.print(f"Last live telemetry sample: {state.get('last_telemetry_at') or 'never'}")
    console.print(f"Stored events: {len(state.get('events', []))}")

    if latest:
        console.print(f"Live service status: [bold]{str(latest.get('overall', 'unknown')).upper()}[/bold]")
        for probe in latest.get("probes", []):
            console.print(
                f"  {probe.get('id')}: {probe.get('status')} | "
                f"HTTP {probe.get('http_status') or '—'} | "
                f"response/Hello {_latency(probe.get('latency_ms'))} | "
                f"TCP {_latency((probe.get('tcp_connect') or {}).get('avg_ms'))} | "
                f"Gateway WS {_latency(probe.get('ping_rtt_ms'))}"
            )
        status_page = latest.get("status_page") or {}
        if status_page:
            summary = status_page.get("status") or {}
            counts = status_page.get("component_counts") or {}
            console.print(
                f"Official status: {summary.get('description')} | "
                f"{counts.get('total', 0)} components | "
                f"{counts.get('regions', 0)} Voice regions"
            )
            for component in status_page.get("components", []):
                group = component.get("group_name") or "Core services"
                console.print(
                    f"  {group} / {component.get('name')}: {component.get('status')}"
                )
        status_history = latest.get("status_history") or {}
        if status_history:
            console.print(
                f"Status history: {len(status_history.get('incidents', []))} incidents | "
                f"{len(status_history.get('maintenances', []))} maintenances | "
                f"last refresh {status_history.get('last_fetched_at') or 'never'}"
            )

    if rollups:
        table = Table(title="Local probe sample statistics · last 24 hours")
        table.add_column("Probe")
        table.add_column("Samples", justify="right")
        table.add_column("Up", justify="right")
        table.add_column("Availability", justify="right")
        table.add_column("Request / Hello p50", justify="right")
        table.add_column("Request / Hello p95", justify="right")
        table.add_column("TCP p50", justify="right")
        table.add_column("TCP loss", justify="right")
        table.add_column("Gateway WS p50", justify="right")
        for probe_id, values in rollups.items():
            table.add_row(
                probe_id,
                str(values["samples"]),
                str(values["up_samples"]),
                f"{values['availability_pct']:.2f}%",
                _latency(values["latency_ms_p50"]),
                _latency(values["latency_ms_p95"]),
                _latency(values.get("tcp_connect_ms_p50")),
                (
                    f"{values['tcp_packet_loss_pct_avg']:.2f}%"
                    if isinstance(values.get("tcp_packet_loss_pct_avg"), (int, float))
                    else "—"
                ),
                _latency(values.get("ping_rtt_ms_p50")),
            )
        console.print(table)

    for source, health in sorted(state.get("source_health", {}).items()):
        if source.startswith("telemetry:"):
            continue
        status = health.get("status", "unknown")
        last_success = health.get("last_success_at", "never")
        console.print(f"{source}: {status} | last success: {last_success}")
        if health.get("message"):
            console.print(f"  [dim]{health['message']}[/dim]")
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    """Inspect local runtime, writable state, DNS and proxy configuration safely."""
    data_dir = args.data_dir.expanduser()
    state_path = data_dir / "state.json"
    writable = False
    write_error: str | None = None
    state: dict[str, Any] | None = None
    state_error: str | None = None

    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            prefix=".discord-api-trace-doctor-",
            suffix=".tmp",
            dir=data_dir,
            delete=True,
        ) as handle:
            handle.write("ok")
            handle.flush()
        writable = True
    except OSError as exc:
        write_error = str(exc)[:400]

    try:
        state = StateStore(state_path).load()
    except (OSError, ValueError) as exc:
        state_error = str(exc)[:600]

    proxies = getproxies()
    proxy_schemes = sorted(
        str(key).casefold()
        for key, value in proxies.items()
        if value and str(key).casefold() not in ("no", "no_proxy")
    )
    https_proxy_value = proxies.get("https") or proxies.get("all") or ""
    https_proxy_scheme = urlsplit(str(https_proxy_value)).scheme.casefold()
    proxy_guidance = None
    if https_proxy_scheme == "https":
        proxy_guidance = (
            "HTTPS_PROXY uses an HTTPS-scheme proxy listener. If the proxy only supports "
            "ordinary HTTP CONNECT, set HTTPS_PROXY to an http://proxy-host:port URL. "
            "The destination connection remains HTTPS with certificate validation enabled."
        )
    bypass = {
        host: proxy_bypass(host)
        for host in ("discord.com", "discord.gg", "discordstatus.com")
    }
    addresses, dns_ms, dns_error = resolve_host("discord.com")
    tls_trust = tls_trust_configuration_summary()

    report = {
        "version": __version__,
        "runtime": {
            "python": platform.python_version(),
            "implementation": platform.python_implementation(),
            "platform": platform.platform(),
            "executable": sys.executable,
        },
        "state": {
            "directory": str(data_dir),
            "file": str(state_path),
            "exists": state_path.exists(),
            "writable": writable,
            "write_error": write_error,
            "readable": state is not None,
            "read_error": state_error,
            "schema_version": state.get("schema_version") if state else None,
            "stored_events": len(state.get("events", [])) if state else None,
            "telemetry_samples": len(state.get("telemetry_history", [])) if state else None,
            "gateway_url_cached": bool(state.get("gateway_url")) if state else False,
            "last_telemetry_at": state.get("last_telemetry_at") if state else None,
            "status_history_last_fetched_at": (
                state.get("status_history_last_fetched_at") if state else None
            ),
        },
        "tls": tls_trust,
        "network": {
            "proxy_schemes_configured": proxy_schemes,
            "https_proxy_scheme": https_proxy_scheme or None,
            "proxy_guidance": proxy_guidance,
            "discord_proxy_bypass": bypass.get("discord.com", False),
            "proxy_bypass_by_host": bypass,
            "proxy_note": (
                "Only proxy schemes and bypass decisions are shown. Proxy URLs and "
                "credentials are deliberately omitted."
            ),
            "dns": {
                "host": "discord.com",
                "scope": "local OS resolver",
                "addresses": addresses,
                "latency_ms": dns_ms,
                "error": dns_error,
            },
        },
    }

    if getattr(args, "json", False):
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        console.print(f"Discord API Trace v{__version__} · Local diagnostics")
        console.print(
            f"Runtime: Python {report['runtime']['python']} "
            f"({report['runtime']['implementation']})"
        )
        console.print(f"Platform: {report['runtime']['platform']}")
        console.print(f"State file: {state_path}")
        console.print(
            f"State read: {'OK' if state is not None else 'FAILED'} | "
            f"Writable: {'YES' if writable else 'NO'} | "
            f"Schema: {report['state']['schema_version'] or 'unknown'}"
        )
        console.print(
            f"Stored telemetry samples: {report['state']['telemetry_samples'] or 0} | "
            f"Events: {report['state']['stored_events'] or 0}"
        )
        console.print(
            f"Gateway URL cached: {'YES' if report['state']['gateway_url_cached'] else 'NO'}"
        )
        console.print(
            f"Environment proxy schemes: {', '.join(proxy_schemes) or 'none detected'}"
        )
        console.print(
            "TLS certificate verification: REQUIRED | "
            f"native OS trust store: {'enabled' if tls_trust['system_trust_store'] else 'unavailable'}"
        )
        for source, status in tls_trust["additional_ca_sources"].items():
            if status["configured"]:
                console.print(
                    f"Additional CA source {source}: "
                    f"{'available' if status['available'] else 'MISSING/INVALID'}"
                )
        if proxy_guidance:
            console.print(f"[yellow]Proxy TLS guidance:[/yellow] {proxy_guidance}")
        for host, is_bypassed in bypass.items():
            console.print(
                f"Proxy bypass for {host}: {'yes' if is_bypassed else 'no/unspecified'}"
            )
        console.print(
            f"Local DNS for discord.com: {len(addresses)} address(es) in {dns_ms:.2f} ms"
            if dns_ms is not None
            else f"Local DNS for discord.com failed: {dns_error}"
        )
        if write_error:
            console.print(f"[red]State directory write failed:[/red] {write_error}")
        if state_error:
            console.print(f"[red]State read failed:[/red] {state_error}")

    return 0 if writable and state is not None else 1


def cmd_metrics(args: argparse.Namespace) -> int:
    """Write local and remote-vantage Prometheus text exposition."""
    state = StateStore(args.data_dir / "state.json").load()
    vantage_store = VantageStore(
        args.data_dir / "vantages.sqlite3",
        manage_retention=False,
    )
    sys.stdout.write(render_prometheus(state))
    sys.stdout.write(render_vantage_prometheus(vantage_store.summaries(hours=24)))
    return 0


def _request_trace_records(
    data_dir: Path,
    *,
    limit: int = 50,
    probe_id: str | None = None,
) -> list[dict[str, Any]]:
    """Read the most recent request spans retained in local telemetry history."""
    state = StateStore(data_dir / "state.json").load()
    records: list[dict[str, Any]] = []
    for sample in state.get("telemetry_history", []):
        if not isinstance(sample, dict):
            continue
        sample_timestamp = sample.get("timestamp")
        for probe in sample.get("probes", []):
            if not isinstance(probe, dict):
                continue
            current_probe_id = str(probe.get("id") or "unknown")
            if probe_id and current_probe_id.casefold() != probe_id.casefold():
                continue
            for span in probe.get("spans", []):
                if not isinstance(span, dict):
                    continue
                record = dict(span)
                record["probe_id"] = current_probe_id
                record["sample_timestamp"] = sample_timestamp
                records.append(record)

    records.sort(
        key=lambda item: str(item.get("started_at") or item.get("sample_timestamp") or ""),
        reverse=True,
    )
    return records[:limit]


def cmd_traces(args: argparse.Namespace) -> int:
    """Show safe, local HTTP request spans from retained monitor samples."""
    records = _request_trace_records(
        args.data_dir,
        limit=args.limit,
        probe_id=args.probe,
    )
    if args.json:
        print(json.dumps({"count": len(records), "traces": records}, indent=2, ensure_ascii=False))
        return 0

    if not records:
        console.print("[yellow]No request spans are stored yet. Run 'discord-api-trace trace' or 'watch' first.[/yellow]")
        return 0

    table = Table(title=f"Recent HTTP request traces · {len(records)} span(s)", box=box.SIMPLE)
    table.add_column("TIME", no_wrap=True)
    table.add_column("PROBE", no_wrap=True)
    table.add_column("REQUEST", overflow="fold")
    table.add_column("HTTP", no_wrap=True)
    table.add_column("DURATION", justify="right", no_wrap=True)
    table.add_column("TRY", justify="right", no_wrap=True)
    table.add_column("TRACE ID", no_wrap=True)
    for record in records:
        status = record.get("http_status")
        status_text = str(status) if status is not None else str(record.get("error_type") or "—")
        status_style = (
            "green"
            if record.get("status") == "ok"
            else "yellow"
            if record.get("outcome") == "rate_limited"
            else "red"
        )
        duration = record.get("duration_ms")
        duration_text = f"{duration:.2f} ms" if isinstance(duration, (int, float)) else "—"
        table.add_row(
            str(record.get("started_at") or record.get("sample_timestamp") or "—"),
            str(record.get("probe_id") or "unknown"),
            f"{record.get('method', 'GET')} {record.get('route', '/')}",
            f"[{status_style}]{status_text}[/{status_style}]",
            duration_text,
            str(record.get("attempt", "—")),
            str(record.get("trace_id") or "")[:12],
        )
    console.print(table)
    console.print(
        "[dim]Trace IDs are local correlation IDs. Request bodies, authorization headers, cookies, "
        "and URL query strings are not stored in these spans.[/dim]"
    )
    return 0


def cmd_history(args: argparse.Namespace) -> int:
    state = StateStore(args.data_dir / "state.json").load()
    events = state.get("events", [])[: args.limit]
    if args.json:
        print(json.dumps(events, indent=2, ensure_ascii=False))
    elif events:
        _render_events(events)
    else:
        console.print("No events stored yet. Run trace/watch or scan first.")
    return 0


def _add_ping_arguments(ping_parser: argparse.ArgumentParser) -> None:
    ping_parser.add_argument(
        "--target",
        choices=("gateway", "api", "web", "cdn", "media", "invites", "status", "docs", "all"),
        default="gateway",
        help="Discord service edge to probe (default: gateway)",
    )
    ping_parser.add_argument(
        "--mode",
        choices=("auto", "icmp", "tcp"),
        default="auto",
        help="Measurement: ICMP Echo first with TCP fallback (auto), ICMP only, or TCP only",
    )
    ping_parser.add_argument(
        "--interval",
        type=float,
        default=1.0,
        help="Seconds between samples (default: 1.0; minimum: 0.25)",
    )
    ping_parser.add_argument(
        "--count",
        type=int,
        default=0,
        help="Number of samples; 0 runs until Ctrl+C (default: 0)",
    )
    ping_parser.add_argument(
        "--timeout",
        type=float,
        default=2.0,
        help="Timeout per ICMP Echo or TCP connect attempt in seconds (default: 2.0)",
    )
    ping_parser.add_argument("--json", action="store_true", help="Emit newline-delimited JSON samples")


def cmd_netdiag(args: argparse.Namespace) -> int:
    """Run focused, layered DNS/TCP/UDP/TLS/HTTP/WebSocket diagnostics."""
    result = run_network_diagnostics(
        args.host,
        timeout=args.timeout,
        samples=args.samples,
        include_udp=not args.no_stun,
        include_icmp=not args.no_icmp,
        include_doh=not args.no_doh,
        include_dot=not args.no_dot,
        include_websocket=not args.no_websocket,
        include_http3=not args.no_http3,
        include_doq=not args.no_doq,
        include_path=not args.no_path,
        include_doh3=not args.no_doh3,
    )
    if args.json:
        print(json.dumps(result, indent=2))
        return 0

    table = Table(title=f"Discord API Trace · Network diagnostics · {args.host}", box=box.SIMPLE)
    table.add_column("Probe", style="bold")
    table.add_column("Protocol")
    table.add_column("Status")
    table.add_column("Measured RTT / details")
    for probe in result["probes"]:
        status = probe.get("status", "unknown")
        color = {"up": "green", "degraded": "yellow", "down": "red"}.get(status, "dim")
        values = []
        for key, label in (
            ("rtt_ms", "RTT"), ("avg_ms", "avg"), ("tcp_connect_ms", "TCP"),
            ("tls_handshake_ms", "TLS"), ("query_rtt_ms", "DNS"), ("ping_rtt_ms", "WS"),
            ("request_rtt_ms", "H3"), ("connect_ms", "connect"),
            ("quic_connect_ms", "QUIC"),
        ):
            value = probe.get(key)
            if isinstance(value, (int, float)):
                values.append(f"{label} {value:.2f} ms")
        if probe.get("family"):
            values.append(str(probe["family"]))
        if probe.get("hop_count") is not None:
            values.append(f"{probe['hop_count']} hops")
        if probe.get("path_mtu_bytes") is not None:
            values.append(f"PMTU {probe['path_mtu_bytes']} B")
        if isinstance(probe.get("hops"), list):
            route_parts = []
            for hop in probe["hops"][:6]:
                hop_id = hop.get("hop", "?")
                hop_address = hop.get("address") or "*"
                hop_rtt = hop.get("avg_rtt_ms")
                suffix = f" {hop_rtt:.2f}ms" if isinstance(hop_rtt, (int, float)) else ""
                route_parts.append(f"{hop_id}:{hop_address}{suffix}")
            if route_parts:
                values.append("path " + " -> ".join(route_parts))
        if probe.get("http_version"):
            values.append(str(probe["http_version"]))
        if probe.get("http_status") is not None:
            values.append(f"HTTP {probe['http_status']}")
        if probe.get("rcode_name"):
            values.append(str(probe["rcode_name"]))
        if probe.get("tls_version"):
            values.append(str(probe["tls_version"]))
        if probe.get("alpn"):
            values.append(f"ALPN {probe['alpn']}")
        if probe.get("mapped_endpoint"):
            values.append(f"NAT {probe['mapped_endpoint'].get('mapped_address')}:{probe['mapped_endpoint'].get('mapped_port')}")
        bindings = [
            answer["service_binding"]
            for answer in probe.get("answers", [])
            if isinstance(answer, dict) and isinstance(answer.get("service_binding"), dict)
        ]
        if bindings:
            ech_advertised = any(binding.get("ech_config_present") for binding in bindings)
            values.append("ECH config advertised" if ech_advertised else "ECH config not advertised")
        if probe.get("error"):
            values.append(str(probe["error"]))
        if probe.get("reason"):
            values.append(str(probe["reason"]))
        table.add_row(
            probe.get("name", "Probe"),
            probe.get("protocol", ""),
            f"[{color}]{status}[/{color}]",
            " · ".join(values) or "—",
        )
    console.print(table)
    summary = result["summary"]
    console.print(
        f"[bold]Completed:[/bold] {summary['up']} up · {summary['degraded']} degraded · "
        f"{summary['down']} down · {summary['unavailable']} unavailable"
    )
    console.print(
        "[dim]Direct socket probes bypass HTTP proxy settings; HTTPS probes honour HTTPX proxy settings. "
        "HTTP/3 is optional and uses QUIC over UDP/443.[/dim]"
    )
    return 0


def cmd_auth(args: argparse.Namespace) -> int:
    """Authorize this CLI as a GitHub App and verify the requested community actions."""
    client_id = args.client_id or os.environ.get("DISCORD_API_TRACE_GITHUB_CLIENT_ID", "")
    if not client_id.strip():
        stderr_console.print(
            "[red]GitHub App Client ID is not configured.[/red] Create the app and enable "
            "Device Flow (see docs/GITHUB_APP_SETUP.md), then set "
            "DISCORD_API_TRACE_GITHUB_CLIENT_ID."
        )
        return 2

    try:
        with httpx.Client(
            timeout=15.0,
            follow_redirects=False,
            trust_env=True,
            verify=create_verified_ssl_context(),
        ) as client:
            device = request_device_authorization(client, client_id)
            console.print("\n[bold cyan]Discord API Trace · GitHub authorization[/bold cyan]")
            console.print(f"Open: [link={device.verification_uri}]{device.verification_uri}[/link]")
            console.print(f"Enter code: [bold yellow]{device.user_code}[/bold yellow]")
            console.print("Approve the Discord API Trace GitHub App in your browser.")
            try:
                opened = webbrowser.open(device.verification_uri)
            except Exception:
                opened = False
            if not opened:
                console.print("The browser could not be opened automatically; use the URL above.")
            console.print("Waiting for GitHub authorization. Press Ctrl+C to cancel.")
            access_token = poll_for_access_token(client, client_id, device)
            status = check_community_status(client, access_token)
    except GitHubAuthError as exc:
        stderr_console.print(f"[red]GitHub authorization failed:[/red] {exc}")
        return 2
    except KeyboardInterrupt:
        stderr_console.print("\nGitHub authorization cancelled.")
        return 130

    console.print(f"Signed in as [bold]{status.login}[/bold].")
    if status.repository_starred:
        console.print("[green]Repository star verified.[/green]")
    else:
        console.print(
            "[yellow]Star the repository:[/yellow] "
            "https://github.com/flashhez777/discord-api-trace"
        )
    if status.maintainer_follow_exempt:
        console.print("[green]Maintainer account — self-follow check exempt.[/green]")
    elif status.maintainer_followed:
        console.print("[green]Maintainer follow verified.[/green]")
    else:
        console.print(
            "[yellow]Follow the maintainer:[/yellow] https://github.com/flashhez777"
        )

    if not status.complete:
        console.print(
            "After completing the missing GitHub actions, run "
            "[bold]discord-api-trace auth[/bold] again."
        )
        return 1

    console.print("[bold green]GitHub authorization and community checks completed.[/bold green]")
    console.print("The access token was kept in memory and discarded; no token file was created.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="discord-api-trace",
        description=(
            "Trace Discord web/API/CDN/Gateway connectivity and worldwide published "
            "service status; optionally track changelog and OpenAPI changes."
        ),
    )
    parser.add_argument("--version", action="version", version=f"discord-api-trace {__version__}")
    parser.add_argument("--data-dir", type=Path, default=default_data_dir(), help="Directory for local scan and telemetry state")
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

    trace_parser = subparsers.add_parser(
        "trace",
        help="Run live Discord web/API/CDN/Gateway and worldwide status checks once",
    )
    trace_parser.add_argument("--json", action="store_true", help="Print telemetry as JSON")
    trace_parser.set_defaults(func=cmd_trace)

    watch_parser = subparsers.add_parser(
        "watch",
        help="Continuously watch live Discord service and worldwide status telemetry",
    )
    watch_parser.add_argument(
        "--interval",
        type=int,
        default=30,
        help="Telemetry interval in seconds (default: 30; minimum: 15)",
    )
    watch_parser.add_argument("--json", action="store_true", help="Emit one JSON object per sample")
    watch_parser.set_defaults(func=cmd_watch)

    ping_parser = subparsers.add_parser(
        "ping",
        help="Continuously measure real ICMP Echo RTT with a labelled TCP fallback",
    )
    _add_ping_arguments(ping_parser)
    ping_parser.set_defaults(func=cmd_ping)

    agent_parser = subparsers.add_parser(
        "agent",
        help="Measure Discord edge RTT locally and upload signed samples to a remote collector",
    )
    _add_ping_arguments(agent_parser)
    agent_parser.add_argument("--collector-url", required=True, help="HTTPS collector origin (loopback HTTP is allowed for local tests)")
    agent_parser.add_argument("--node-id", required=True, help="Stable per-agent ID matching the collector key file")
    agent_parser.add_argument("--region", help="Self-reported agent location; not independently verified")
    agent_parser.add_argument("--key-env", default="DISCORD_API_TRACE_AGENT_KEY", help="Environment variable holding this node's HMAC secret")
    agent_parser.add_argument("--upload-timeout", type=float, default=5.0, help="Collector request timeout in seconds")
    agent_parser.set_defaults(func=cmd_agent)

    collect_parser = subparsers.add_parser(
        "collect",
        help="Run the authenticated multi-vantage collector on 127.0.0.1",
    )
    collect_parser.add_argument("--key-file", type=Path, required=True, help="JSON file mapping node IDs to unique HMAC secrets")
    collect_parser.add_argument("--port", type=int, default=8787, help="Local collector port (default: 8787)")
    collect_parser.add_argument("--max-samples", type=int, default=500000, help="Maximum retained remote samples (default: 500000)")
    collect_parser.set_defaults(func=cmd_collect)

    vantages_parser = subparsers.add_parser(
        "vantages",
        help="Show latency and availability grouped by remote agent and reported region",
    )
    vantages_parser.add_argument("--hours", type=float, default=24.0, help="Aggregation window in hours (default: 24)")
    vantages_parser.add_argument("--json", action="store_true", help="Print remote vantage summaries as JSON")
    vantages_parser.set_defaults(func=cmd_vantages)

    scan_parser = subparsers.add_parser(
        "scan",
        help="Check Discord changelog, developer documentation, and stable/preview OpenAPI changes",
    )
    scan_parser.add_argument("--json", action="store_true", help="Print the result as JSON")
    scan_parser.set_defaults(func=cmd_scan)

    status_parser = subparsers.add_parser("status", help="Show the latest telemetry and 24-hour local metrics")
    status_parser.add_argument("--json", action="store_true", help="Print the full status report as JSON")
    status_parser.set_defaults(func=cmd_status)

    doctor_parser = subparsers.add_parser(
        "doctor",
        help="Inspect local runtime, state directory, DNS and proxy configuration",
    )
    doctor_parser.add_argument("--json", action="store_true", help="Print diagnostics as JSON")
    doctor_parser.set_defaults(func=cmd_doctor)

    netdiag_parser = subparsers.add_parser(
        "netdiag",
        help="Run advanced ICMP, Happy Eyeballs, route, DNS, TCP/UDP, TLS, HTTPS, WebSocket and QUIC diagnostics",
    )
    netdiag_parser.add_argument("--host", default="discord.com", help="Hostname to test (default: discord.com)")
    netdiag_parser.add_argument("--timeout", type=float, default=3.0, help="Per-probe timeout in seconds (0.2–30)")
    netdiag_parser.add_argument("--samples", type=int, default=3, help="TCP and STUN samples (1–10)")
    netdiag_parser.add_argument("--no-stun", action="store_true", help="Skip UDP STUN/NAT probes")
    netdiag_parser.add_argument("--no-icmp", action="store_true", help="Skip ICMP Echo RTT probes")
    netdiag_parser.add_argument("--no-doh", action="store_true", help="Skip DNS-over-HTTPS probes")
    netdiag_parser.add_argument("--no-dot", action="store_true", help="Skip DNS-over-TLS probes")
    netdiag_parser.add_argument("--no-websocket", action="store_true", help="Skip Discord Gateway WebSocket Ping/Pong")
    netdiag_parser.add_argument("--no-http3", action="store_true", help="Skip optional HTTP/3 over QUIC probe")
    netdiag_parser.add_argument("--no-doq", action="store_true", help="Skip optional DNS-over-QUIC probe")
    netdiag_parser.add_argument("--no-doh3", action="store_true", help="Skip DNS-over-HTTPS over HTTP/3")
    netdiag_parser.add_argument("--no-path", action="store_true", help="Skip native route tracing")
    netdiag_parser.add_argument("--json", action="store_true", help="Print the complete diagnostic report as JSON")
    netdiag_parser.set_defaults(func=cmd_netdiag)

    metrics_parser = subparsers.add_parser(
        "metrics",
        help="Export the latest telemetry and local 24-hour rollups in Prometheus text format",
    )
    metrics_parser.set_defaults(func=cmd_metrics)

    auth_parser = subparsers.add_parser("auth", help="Authorize with GitHub and check repository star/follow status")
    auth_parser.add_argument("--client-id", help="GitHub App Client ID (or DISCORD_API_TRACE_GITHUB_CLIENT_ID)")
    auth_parser.set_defaults(func=cmd_auth)

    traces_parser = subparsers.add_parser(
        "traces",
        help="Inspect recent outbound HTTP request spans and retries",
    )
    traces_parser.add_argument("--limit", type=int, default=50, help="Maximum number of spans to show")
    traces_parser.add_argument("--probe", help="Filter by probe ID, such as discord-api or discord-web")
    traces_parser.add_argument("--json", action="store_true", help="Print request spans as JSON")
    traces_parser.set_defaults(func=cmd_traces)

    history_parser = subparsers.add_parser("history", help="Show previously detected service/API events")    history_parser = subparsers.add_parser("history", help="Show previously detected service/API events")
    history_parser.add_argument("--limit", type=int, default=25, help="Maximum number of events to show")
    history_parser.add_argument("--json", action="store_true", help="Print events as JSON")
    history_parser.set_defaults(func=cmd_history)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if getattr(args, "limit", 1) < 1:
        parser.error("--limit must be at least 1")
    if args.command == "netdiag" and (
        not math.isfinite(args.timeout) or not 0.2 <= args.timeout <= 30
        or not 1 <= args.samples <= 10
    ):
        parser.error("netdiag timeout must be 0.2–30 seconds and samples must be 1–10")
    if args.command == "watch" and args.interval < 1:
        parser.error("--interval must be at least 1 for watch")
    if args.command in ("ping", "agent") and args.interval < 0.25:
        parser.error("--interval must be at least 0.25 for ping/agent")
    if args.command in ("ping", "agent") and (args.count < 0 or not math.isfinite(args.timeout) or args.timeout <= 0):
        parser.error("ping/agent count and timeout must be non-negative/positive")
    if args.command == "vantages" and (not math.isfinite(args.hours) or not 0 < args.hours <= 24 * 365):
        parser.error("--hours must be greater than 0 and at most 8760")
    args.data_dir = args.data_dir.expanduser()
    # doctor must remain usable when the selected state/log directory is not writable.
    log_file = (
        None
        if args.no_log_file or (args.command == "doctor" and args.log_file is None)
        else (args.log_file or args.data_dir / "logs" / "monitor.log")
    )
    try:
        _apply_windows_console_icon()
        configure_logging(
            level=args.log_level,
            log_file=log_file,
            json_logs=args.json_logs,
            console_output=args.command != "watch",
        )
        logger.debug("Using data directory: %s", args.data_dir)
        logger.debug("Persistent log file: %s", log_file or "disabled")
        logger.debug("GitHub token configured for publication scanner: %s", bool(os.environ.get("GITHUB_TOKEN")))
        return int(args.func(args))
    except (OSError, ValueError, sqlite3.Error) as exc:
        console.print(f"[red]Fatal error:[/red] {exc}")
        logger.exception("Fatal CLI error")
        return 1

_BASE_CLI_MAIN = main


def _dispatch_console_command(command: list[str] | tuple[str, ...]) -> int:
    """Run one menu action through the same command handlers as the scripted CLI."""
    if command and command[0] == "api":
        from .api_catalog import main as api_main
        return api_main(["--data-dir", str(default_data_dir()), *command[1:]])
    return _BASE_CLI_MAIN(["--data-dir", str(default_data_dir()), *command])


def main(argv: list[str] | None = None) -> int:
    """Enter the interactive CLI home screen by default in a real terminal."""
    actual = list(sys.argv[1:] if argv is None else argv)
    if actual and actual[0] == "api":
        from .api_catalog import main as api_main
        return api_main(actual[1:])
    if actual == ["ui"] or (not actual and sys.stdin.isatty() and sys.stdout.isatty()):
        from .console_ui import run_console_ui
        return run_console_ui(_dispatch_console_command)
    if not actual:
        build_parser().print_help()
        console.print()
        console.print("[dim]Run 'discord-api-trace ui' in an interactive terminal.[/dim]")
        return 0
    return _BASE_CLI_MAIN(actual)


if __name__ == "__main__":
    sys.exit(main())
