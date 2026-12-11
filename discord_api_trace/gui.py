"""Single-window desktop application for Discord API Trace.

The GUI uses only the Python standard library plus the project's existing
telemetry and diagnostics modules. Network work always runs in background
threads; Tk widgets are updated only by the main event loop.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from queue import Empty, Queue
from typing import Any

from . import __version__
from .diagnostics import run_network_diagnostics
from .logging_config import configure_logging
from .telemetry import collect_telemetry

logger = logging.getLogger("discord_api_trace.gui")


def _latency(value: Any) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "—"
    return f"{value:.2f} ms"


def dashboard_probe_row(probe: dict[str, Any]) -> tuple[str, ...]:
    """Convert one telemetry probe to stable, GUI-ready table values."""
    dns = probe.get("dns") if isinstance(probe.get("dns"), dict) else {}
    tls = probe.get("tls") if isinstance(probe.get("tls"), dict) else {}
    tcp = probe.get("tcp_connect") if isinstance(probe.get("tcp_connect"), dict) else {}
    tls_text = str(tls.get("version") or "—")
    days = tls.get("days_remaining")
    if isinstance(days, (int, float)) and not isinstance(days, bool):
        tls_text += f" · {days:g}d"
    return (
        str(probe.get("label") or probe.get("id") or "Unknown"),
        str(probe.get("status") or "unknown").upper(),
        str(probe.get("http_status") or "—"),
        _latency(probe.get("latency_ms")),
        _latency(tcp.get("avg_ms")),
        _latency(probe.get("ping_rtt_ms")),
        str(len(dns.get("addresses") or [])),
        tls_text,
    )


def diagnostic_probe_row(probe: dict[str, Any]) -> tuple[str, str, str, str]:
    """Create readable diagnostic table values without assuming optional fields exist."""
    details: list[str] = []
    for key, label in (
        ("rtt_ms", "RTT"),
        ("avg_ms", "avg"),
        ("tcp_connect_ms", "TCP"),
        ("tls_handshake_ms", "TLS"),
        ("query_rtt_ms", "DNS"),
        ("ping_rtt_ms", "WS"),
        ("request_rtt_ms", "HTTP/3"),
        ("quic_connect_ms", "QUIC"),
        ("connect_ms", "connect"),
    ):
        value = probe.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            details.append(f"{label} {value:.2f} ms")

    if probe.get("http_version"):
        details.append(str(probe["http_version"]))
    if probe.get("http_status") is not None:
        details.append(f"HTTP {probe['http_status']}")
    if probe.get("tls_version"):
        details.append(str(probe["tls_version"]))
    if probe.get("alpn"):
        details.append(f"ALPN {probe['alpn']}")
    if probe.get("family"):
        details.append(str(probe["family"]))
    if probe.get("hop_count") is not None:
        hop_text = f"{probe['hop_count']} hops"
        if probe.get("responding_hops") is not None:
            hop_text += f" ({probe['responding_hops']} responding)"
        details.append(hop_text)
    if probe.get("path_mtu_bytes") is not None:
        details.append(f"PMTU {probe['path_mtu_bytes']} B")

    hops = probe.get("hops")
    if isinstance(hops, list):
        path = []
        for hop in hops[:6]:
            if not isinstance(hop, dict):
                continue
            hop_id = hop.get("hop", "?")
            address = hop.get("address") or "*"
            rtt = hop.get("avg_rtt_ms")
            suffix = f" {rtt:.2f}ms" if isinstance(rtt, (int, float)) else ""
            path.append(f"{hop_id}:{address}{suffix}")
        if path:
            details.append("path " + " -> ".join(path))

    if probe.get("rcode_name"):
        details.append(str(probe["rcode_name"]))
    if probe.get("reason"):
        details.append(str(probe["reason"]))
    if probe.get("error"):
        details.append(str(probe["error"]))
    return (
        str(probe.get("name") or "Probe"),
        str(probe.get("protocol") or ""),
        str(probe.get("status") or "unknown").upper(),
        " · ".join(details) or "—",
    )


def _default_data_dir() -> Path:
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


def main() -> int:
    """Open the desktop dashboard; this is the installed app's GUI entry point."""
    data_dir = _default_data_dir()
    log_file = data_dir / "logs" / "monitor.log"
    try:
        configure_logging(level="INFO", log_file=log_file, console_output=False)
    except OSError:
        logging.basicConfig(level=logging.INFO)

    try:
        import tkinter as tk
        from tkinter import messagebox, scrolledtext, ttk
    except ImportError:
        logger.exception("Tkinter is unavailable in this Python installation")
        return 2

    try:
        root = tk.Tk()
    except tk.TclError:
        logger.exception("The desktop display could not be initialized")
        return 2

    class DiscordApiTraceApp:
        def __init__(self, window: Any) -> None:
            self.root = window
            self.root.title(f"Discord API Trace · {__version__}")
            self.root.geometry("1220x790")
            self.root.minsize(980, 650)
            self.root.configure(background="#111827")
            self.closed = False
            self.data_dir = data_dir
            self.executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="discord-api-trace")
            self.completed: Queue[tuple[str, Future[Any]]] = Queue()
            self.busy: set[str] = set()
            self.diagnostic_results: dict[str, dict[str, Any]] = {}
            self.event_results: dict[str, dict[str, Any]] = {}
            self.interval_var = tk.IntVar(value=30)
            self.auto_refresh_var = tk.BooleanVar(value=True)
            self.host_var = tk.StringVar(value="discord.com")
            self.timeout_var = tk.StringVar(value="3")
            self.samples_var = tk.IntVar(value=3)
            self.status_var = tk.StringVar(value="Connecting to Discord services…")
            self.overall_var = tk.StringVar(value="UNKNOWN")
            self.statuspage_var = tk.StringVar(value="Checking official status")
            self.updated_var = tk.StringVar(value="Not updated yet")
            self.events_var = tk.StringVar(value="—")
            self._configure_theme()
            self._build_window()
            self.root.protocol("WM_DELETE_WINDOW", self.close)
            self.root.after(150, self._drain_completed)
            self.root.after(350, self.refresh)
            self._schedule_auto_refresh()

        def _configure_theme(self) -> None:
            style = ttk.Style(self.root)
            try:
                style.theme_use("clam")
            except tk.TclError:
                pass
            style.configure(
                ".",
                background="#111827",
                foreground="#e5e7eb",
                fieldbackground="#1f2937",
                bordercolor="#374151",
                troughcolor="#1f2937",
                font=("Segoe UI", 10),
            )
            style.configure("TFrame", background="#111827")
            style.configure("Card.TFrame", background="#1f2937", relief="flat")
            style.configure("TLabel", background="#111827", foreground="#e5e7eb")
            style.configure("Muted.TLabel", foreground="#9ca3af")
            style.configure("Title.TLabel", font=("Segoe UI Semibold", 18), foreground="#ffffff")
            style.configure("CardTitle.TLabel", background="#1f2937", foreground="#9ca3af")
            style.configure("CardValue.TLabel", background="#1f2937", foreground="#ffffff", font=("Segoe UI Semibold", 15))
            style.configure("Accent.TButton", background="#5865f2", foreground="#ffffff", padding=(14, 8))
            style.map("Accent.TButton", background=[("active", "#4752c4"), ("disabled", "#374151")])
            style.configure("TNotebook", background="#111827", borderwidth=0)
            style.configure("TNotebook.Tab", padding=(18, 9), background="#1f2937", foreground="#d1d5db")
            style.map("TNotebook.Tab", background=[("selected", "#374151")], foreground=[("selected", "#ffffff")])
            style.configure("Treeview", background="#1f2937", fieldbackground="#1f2937", foreground="#e5e7eb", rowheight=27, borderwidth=0)
            style.configure("Treeview.Heading", background="#374151", foreground="#f9fafb", padding=7)
            style.map("Treeview", background=[("selected", "#3b438f")], foreground=[("selected", "#ffffff")])

        def _build_window(self) -> None:
            icon = Path(__file__).resolve().parent / "assets" / "discord.ico"
            if icon.is_file():
                try:
                    self.root.iconbitmap(default=str(icon))
                except tk.TclError:
                    logger.debug("The Discord icon could not be applied to this desktop window")

            outer = ttk.Frame(self.root, padding=(22, 18))
            outer.pack(fill="both", expand=True)

            header = ttk.Frame(outer)
            header.pack(fill="x", pady=(0, 15))
            title_area = ttk.Frame(header)
            title_area.pack(side="left", fill="x", expand=True)
            ttk.Label(title_area, text="DISCORD API TRACE", style="Title.TLabel").pack(anchor="w")
            ttk.Label(
                title_area,
                text="Live service health · network diagnostics · incident history",
                style="Muted.TLabel",
            ).pack(anchor="w", pady=(3, 0))

            header_right = ttk.Frame(header)
            header_right.pack(side="right")
            ttk.Label(header_right, textvariable=self.status_var, style="Muted.TLabel").pack(side="left", padx=(0, 12))
            ttk.Button(header_right, text="Refresh now", style="Accent.TButton", command=self.refresh).pack(side="right")

            self.notebook = ttk.Notebook(outer)
            self.notebook.pack(fill="both", expand=True)
            self.dashboard_tab = ttk.Frame(self.notebook, padding=14)
            self.diagnostics_tab = ttk.Frame(self.notebook, padding=14)
            self.events_tab = ttk.Frame(self.notebook, padding=14)
            self.settings_tab = ttk.Frame(self.notebook, padding=14)
            self.notebook.add(self.dashboard_tab, text="Dashboard")
            self.notebook.add(self.diagnostics_tab, text="Network diagnostics")
            self.notebook.add(self.events_tab, text="Incidents & events")
            self.notebook.add(self.settings_tab, text="Settings")
            self._build_dashboard()
            self._build_diagnostics()
            self._build_events()
            self._build_settings()

            footer = ttk.Frame(outer)
            footer.pack(fill="x", pady=(12, 0))
            ttk.Label(footer, text=f"Version {__version__}  ·  Data: {self.data_dir}", style="Muted.TLabel").pack(side="left")
            ttk.Label(footer, text="All network probes run in the background", style="Muted.TLabel").pack(side="right")

        def _card(self, parent: Any, title: str, variable: Any) -> Any:
            card = ttk.Frame(parent, style="Card.TFrame", padding=(14, 11))
            ttk.Label(card, text=title.upper(), style="CardTitle.TLabel").pack(anchor="w")
            ttk.Label(card, textvariable=variable, style="CardValue.TLabel").pack(anchor="w", pady=(8, 0))
            return card

        def _tree(self, parent: Any, columns: tuple[str, ...], headings: tuple[str, ...], widths: tuple[int, ...]) -> Any:
            container = ttk.Frame(parent)
            container.pack(fill="both", expand=True)
            tree = ttk.Treeview(container, columns=columns, show="headings", selectmode="browse")
            for column, heading, width in zip(columns, headings, widths):
                tree.heading(column, text=heading)
                tree.column(column, width=width, minwidth=65, anchor="w", stretch=True)
            vertical = ttk.Scrollbar(container, orient="vertical", command=tree.yview)
            horizontal = ttk.Scrollbar(container, orient="horizontal", command=tree.xview)
            tree.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
            tree.grid(row=0, column=0, sticky="nsew")
            vertical.grid(row=0, column=1, sticky="ns")
            horizontal.grid(row=1, column=0, sticky="ew")
            container.rowconfigure(0, weight=1)
            container.columnconfigure(0, weight=1)
            return tree

        def _build_dashboard(self) -> None:
            cards = ttk.Frame(self.dashboard_tab)
            cards.pack(fill="x", pady=(0, 14))
            for column in range(4):
                cards.columnconfigure(column, weight=1)
            self._card(cards, "Discord services", self.overall_var).grid(row=0, column=0, sticky="ew", padx=(0, 8))
            self._card(cards, "Official status", self.statuspage_var).grid(row=0, column=1, sticky="ew", padx=4)
            self._card(cards, "Last updated", self.updated_var).grid(row=0, column=2, sticky="ew", padx=4)
            self._card(cards, "Active events", self.events_var).grid(row=0, column=3, sticky="ew", padx=(8, 0))
            ttk.Label(self.dashboard_tab, text="SERVICE CONNECTIVITY", style="Muted.TLabel").pack(anchor="w", pady=(0, 7))
            self.service_tree = self._tree(
                self.dashboard_tab,
                ("service", "state", "http", "response", "tcp", "ws", "dns", "tls"),
                ("Service", "State", "HTTP", "Response RTT", "TCP RTT", "WS RTT", "DNS", "TLS"),
                (245, 100, 65, 110, 110, 110, 55, 140),
            )
            ttk.Label(self.dashboard_tab, text="STATUS & DIAGNOSTIC NOTES", style="Muted.TLabel").pack(anchor="w", pady=(12, 6))
            self.dashboard_details = scrolledtext.ScrolledText(
                self.dashboard_tab,
                height=7,
                background="#0b1220",
                foreground="#d1d5db",
                insertbackground="#ffffff",
                relief="flat",
                wrap="word",
                font=("Segoe UI", 9),
            )
            self.dashboard_details.pack(fill="both", expand=False)
            self.dashboard_details.insert("1.0", "Waiting for the first telemetry sample…")
            self.dashboard_details.configure(state="disabled")

        def _build_diagnostics(self) -> None:
            controls = ttk.Frame(self.diagnostics_tab)
            controls.pack(fill="x", pady=(0, 12))
            ttk.Label(controls, text="Target host").pack(side="left")
            host = ttk.Entry(controls, textvariable=self.host_var, width=28)
            host.pack(side="left", padx=(7, 14))
            ttk.Label(controls, text="Timeout (s)").pack(side="left")
            ttk.Entry(controls, textvariable=self.timeout_var, width=7).pack(side="left", padx=(7, 14))
            ttk.Label(controls, text="Samples").pack(side="left")
            ttk.Spinbox(controls, from_=1, to=10, textvariable=self.samples_var, width=4).pack(side="left", padx=(7, 14))
            self.diag_button = ttk.Button(controls, text="Run full network test", style="Accent.TButton", command=self.run_diagnostics)
            self.diag_button.pack(side="right")
            ttk.Label(
                self.diagnostics_tab,
                text="DNS · TCP · UDP · TLS · HTTPS · HTTP/3 · WebSocket · ICMP · route tracing",
                style="Muted.TLabel",
            ).pack(anchor="w", pady=(0, 8))
            self.diagnostic_tree = self._tree(
                self.diagnostics_tab,
                ("probe", "protocol", "status", "details"),
                ("Probe", "Protocol", "Status", "Measured RTT / details"),
                (240, 110, 110, 650),
            )
            self.diagnostic_tree.bind("<<TreeviewSelect>>", self._show_diagnostic_details)
            self.diagnostic_details = scrolledtext.ScrolledText(
                self.diagnostics_tab,
                height=7,
                background="#0b1220",
                foreground="#d1d5db",
                insertbackground="#ffffff",
                relief="flat",
                wrap="word",
                font=("Consolas", 9),
            )
            self.diagnostic_details.pack(fill="x", pady=(10, 0))
            self.diagnostic_details.insert("1.0", "Select a probe to inspect its complete diagnostic record.")
            self.diagnostic_details.configure(state="disabled")

        def _build_events(self) -> None:
            self.event_tree = self._tree(
                self.events_tab,
                ("date", "status", "impact", "source", "title"),
                ("Date", "Status", "Impact", "Source", "Incident / event"),
                (165, 120, 100, 180, 600),
            )
            self.event_tree.bind("<<TreeviewSelect>>", self._show_event_details)
            self.event_details = scrolledtext.ScrolledText(
                self.events_tab,
                height=8,
                background="#0b1220",
                foreground="#d1d5db",
                insertbackground="#ffffff",
                relief="flat",
                wrap="word",
                font=("Segoe UI", 9),
            )
            self.event_details.pack(fill="x", pady=(10, 0))
            self.event_details.insert("1.0", "Select an incident or event to read its details.")
            self.event_details.configure(state="disabled")

        def _build_settings(self) -> None:
            panel = ttk.Frame(self.settings_tab)
            panel.pack(fill="x", anchor="nw")
            ttk.Label(panel, text="Live monitoring", style="Title.TLabel").grid(row=0, column=0, sticky="w", pady=(0, 12))
            ttk.Checkbutton(
                panel,
                text="Automatically refresh Discord service telemetry",
                variable=self.auto_refresh_var,
                command=self._schedule_auto_refresh,
            ).grid(row=1, column=0, sticky="w", pady=5)
            ttk.Label(panel, text="Refresh interval (seconds)").grid(row=2, column=0, sticky="w", pady=5)
            ttk.Spinbox(panel, from_=15, to=3600, increment=5, textvariable=self.interval_var, width=9).grid(row=2, column=1, sticky="w", padx=12)
            ttk.Button(panel, text="Apply interval", command=self._schedule_auto_refresh).grid(row=2, column=2, sticky="w")
            ttk.Separator(panel).grid(row=3, column=0, columnspan=3, sticky="ew", pady=18)
            ttk.Label(panel, text="Local files", style="Title.TLabel").grid(row=4, column=0, sticky="w", pady=(0, 10))
            ttk.Label(panel, text=str(self.data_dir)).grid(row=5, column=0, columnspan=3, sticky="w", pady=4)
            ttk.Button(panel, text="Open data folder", command=lambda: self._open_path(self.data_dir)).grid(row=6, column=0, sticky="w", pady=6)
            ttk.Button(panel, text="Open log folder", command=lambda: self._open_path(self.data_dir / "logs")).grid(row=6, column=1, sticky="w", pady=6)
            ttk.Label(
                panel,
                text="This desktop app keeps network work off the UI thread and never changes DNS, proxy, firewall, or system network settings.",
                style="Muted.TLabel",
                wraplength=900,
            ).grid(row=7, column=0, columnspan=3, sticky="w", pady=(20, 0))

        def _open_path(self, path: Path) -> None:
            try:
                path.mkdir(parents=True, exist_ok=True)
                if os.name == "nt":
                    os.startfile(str(path))  # type: ignore[attr-defined]
                elif sys.platform == "darwin":
                    subprocess.Popen(["open", str(path)])
                else:
                    subprocess.Popen(["xdg-open", str(path)])
            except OSError as exc:
                messagebox.showerror("Could not open folder", str(exc), parent=self.root)

        def _submit(self, kind: str, operation: Any, *args: Any, **kwargs: Any) -> None:
            if kind in self.busy or self.closed:
                return
            self.busy.add(kind)
            self.status_var.set(f"Running {kind}…")
            future = self.executor.submit(operation, *args, **kwargs)
            future.add_done_callback(lambda completed, name=kind: self.completed.put((name, completed)))

        def refresh(self) -> None:
            self._submit("telemetry", collect_telemetry, str(self.data_dir))

        def run_diagnostics(self) -> None:
            host = self.host_var.get().strip()
            try:
                timeout = float(self.timeout_var.get())
                samples = int(self.samples_var.get())
            except (TypeError, ValueError):
                messagebox.showwarning("Invalid settings", "Timeout and sample count must be numeric.", parent=self.root)
                return
            if not host or any(char.isspace() for char in host) or "/" in host:
                messagebox.showwarning("Invalid target", "Enter a hostname, not a URL or path.", parent=self.root)
                return
            if not 0.2 <= timeout <= 30 or not 1 <= samples <= 10:
                messagebox.showwarning("Invalid settings", "Timeout must be 0.2–30 seconds and samples must be 1–10.", parent=self.root)
                return
            self._submit(
                "diagnostics",
                run_network_diagnostics,
                host,
                timeout=timeout,
                samples=samples,
            )

        def _drain_completed(self) -> None:
            if self.closed:
                return
            while True:
                try:
                    kind, future = self.completed.get_nowait()
                except Empty:
                    break
                self.busy.discard(kind)
                try:
                    result = future.result()
                except Exception as exc:
                    logger.exception("%s job failed", kind)
                    self.status_var.set(f"{kind.title()} failed: {exc}")
                    continue
                if kind == "telemetry":
                    self._display_telemetry(result)
                elif kind == "diagnostics":
                    self._display_diagnostics(result)
            self.root.after(150, self._drain_completed)

        def _display_telemetry(self, result: dict[str, Any]) -> None:
            overall = str(result.get("overall") or "unknown").upper()
            self.overall_var.set(overall)
            status_page = result.get("status_page") or {}
            published = status_page.get("status") or {}
            self.statuspage_var.set(str(published.get("description") or "Unavailable"))
            self.updated_var.set(datetime.now().astimezone().strftime("%H:%M:%S"))
            incidents = status_page.get("incidents") or []
            new_events = result.get("new_events") or []
            self.events_var.set(str(len(incidents) + len(new_events)))
            for item in self.service_tree.get_children():
                self.service_tree.delete(item)
            for probe in result.get("probes") or []:
                self.service_tree.insert("", "end", values=dashboard_probe_row(probe))
            self._populate_events(result)
            history = result.get("status_history") or {}
            errors = result.get("errors") or []
            notes = [
                f"Overall service state: {overall}",
                f"Official Discord Statuspage: {self.statuspage_var.get()}",
                f"Local network vantage: {result.get('vantage', 'local')}",
                f"Active incidents: {len(incidents)}",
                f"Archived incidents: {len(history.get('incidents') or [])}",
                f"Maintenance records: {len(history.get('maintenances') or [])}",
            ]
            if history.get("error"):
                notes.append(f"Incident history refresh: {history['error']}")
            if errors:
                notes.append("")
                notes.append("Probe errors and warnings:")
                notes.extend(
                    f"{error.get('label') or error.get('id') or 'Probe'}: {error.get('error') or 'Check failed'}"
                    for error in errors[:12]
                )
            self._set_text(self.dashboard_details, "\\n".join(notes))
            self.status_var.set(f"Dashboard updated · {overall}")
            self.root.title(f"Discord API Trace · {overall} · {__version__}")
            logger.info("Desktop telemetry refreshed: %s", overall)

        def _populate_events(self, result: dict[str, Any]) -> None:
            for item in self.event_tree.get_children():
                self.event_tree.delete(item)
            self.event_results.clear()
            status_page = result.get("status_page") or {}
            combined: list[dict[str, Any]] = []
            for incident in status_page.get("incidents") or []:
                combined.append({
                    **incident,
                    "source_label": "Discord Statuspage",
                    "date_label": incident.get("updated_at") or incident.get("created_at") or "—",
                    "title": incident.get("name") or "Incident",
                    "description": incident.get("impact") or incident.get("status") or "",
                })
            for event in result.get("new_events") or []:
                combined.append(event)
            history = result.get("status_history") or {}
            for incident in history.get("incidents") or []:
                combined.append({
                    **incident,
                    "source_label": "Incident history",
                    "date_label": incident.get("updated_at") or incident.get("created_at") or "—",
                    "title": incident.get("name") or "Historical incident",
                })
            for event in combined:
                iid = self.event_tree.insert(
                    "", "end",
                    values=(
                        event.get("date_label") or event.get("published_at") or "—",
                        event.get("status") or "—",
                        event.get("impact") or "—",
                        event.get("source_label") or event.get("source") or "Discord",
                        event.get("title") or event.get("name") or "Event",
                    ),
                )
                self.event_results[iid] = event

        def _display_diagnostics(self, result: dict[str, Any]) -> None:
            for item in self.diagnostic_tree.get_children():
                self.diagnostic_tree.delete(item)
            self.diagnostic_results.clear()
            for probe in result.get("probes") or []:
                values = diagnostic_probe_row(probe)
                iid = self.diagnostic_tree.insert("", "end", values=values)
                self.diagnostic_results[iid] = probe
            summary = result.get("summary") or {}
            self.status_var.set(
                "Network test complete · "
                f"{summary.get('up', 0)} up · {summary.get('degraded', 0)} degraded · "
                f"{summary.get('down', 0)} down · {summary.get('unavailable', 0)} unavailable"
            )
            self.notebook.select(self.diagnostics_tab)
            logger.info("Network diagnostics completed: %s", summary)

        def _set_text(self, widget: Any, value: str) -> None:
            widget.configure(state="normal")
            widget.delete("1.0", "end")
            widget.insert("1.0", value)
            widget.configure(state="disabled")

        def _show_diagnostic_details(self, _event: Any = None) -> None:
            selection = self.diagnostic_tree.selection()
            if selection:
                probe = self.diagnostic_results.get(selection[0])
                if probe is not None:
                    self._set_text(self.diagnostic_details, json.dumps(probe, indent=2, ensure_ascii=False))

        def _show_event_details(self, _event: Any = None) -> None:
            selection = self.event_tree.selection()
            if selection:
                event = self.event_results.get(selection[0])
                if event is not None:
                    self._set_text(self.event_details, json.dumps(event, indent=2, ensure_ascii=False))

        def _schedule_auto_refresh(self) -> None:
            if getattr(self, "_refresh_after_id", None):
                try:
                    self.root.after_cancel(self._refresh_after_id)
                except tk.TclError:
                    pass
                self._refresh_after_id = None
            if not self.auto_refresh_var.get() or self.closed:
                return
            try:
                interval = int(self.interval_var.get())
            except (TypeError, ValueError):
                interval = 30
            interval = max(15, min(3600, interval))
            self.interval_var.set(interval)
            self._refresh_after_id = self.root.after(interval * 1000, self._auto_refresh)

        def _auto_refresh(self) -> None:
            self._refresh_after_id = None
            self.refresh()
            self._schedule_auto_refresh()

        def close(self) -> None:
            self.closed = True
            try:
                self.executor.shutdown(wait=False, cancel_futures=True)
            except TypeError:
                self.executor.shutdown(wait=False)
            self.root.destroy()

    try:
        DiscordApiTraceApp(root)
        root.mainloop()
        return 0
    except Exception as exc:
        logger.exception("Desktop application failed to start")
        try:
            messagebox.showerror("Discord API Trace", str(exc), parent=root)
        except Exception:
            pass
        try:
            root.destroy()
        except Exception:
            pass
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
