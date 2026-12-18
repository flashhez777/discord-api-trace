"""Cross-platform local web dashboard and loopback diagnostics agent.

The UI is a responsive installable PWA. Desktop platforms run this module as a
loopback-only local agent and open the dashboard in the user's browser. Mobile
PWA installs use browser-safe probes; raw sockets and ICMP remain OS-agent work.
"""
from __future__ import annotations

import errno
from collections import defaultdict, deque
import gzip
import hashlib
import json
import logging
import math
import mimetypes
import os
import shutil
import subprocess
import sys
import threading
from time import perf_counter
import webbrowser
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from . import __version__
from .diagnostics import run_network_diagnostics
from .logging_config import configure_logging
from .telemetry import collect_telemetry, proxy_configuration_summary
from .state import StateStore
from .api_catalog import read_api_catalog, sync_api_catalog
from .api_observer import (
    build_api_inventory,
    read_api_observer_state,
    run_api_observation,
    summarize_api_surface,
)

logger = logging.getLogger("discord_api_trace.gui")
WEB_ROOT = Path(__file__).resolve().parent / "web"
MAX_REQUEST_BYTES = 16 * 1024


def _is_client_disconnect(error: OSError) -> bool:
    """Return whether an OSError means the peer closed its HTTP connection."""
    if isinstance(error, (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)):
        return True
    winerror = getattr(error, "winerror", None)
    error_number = getattr(error, "errno", None)
    return (
        winerror in {10053, 10054}
        or error_number in {
            errno.EPIPE,
            errno.ECONNRESET,
            errno.ECONNABORTED,
            10053,
            10054,
        }
    )


@lru_cache(maxsize=64)
def _read_dashboard_asset(path: str, modified_ns: int, size: int) -> tuple[bytes, str]:
    """Read an immutable-by-metadata web asset once and return its content plus ETag."""
    body = Path(path).read_bytes()
    return body, '"' + hashlib.sha256(body).hexdigest() + '"'


def _latency(value: Any) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "—"
    return f"{value:.2f} ms"


def dashboard_probe_row(probe: dict[str, Any]) -> tuple[str, ...]:
    """Convert one telemetry probe to stable, dashboard-ready table values."""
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
        ("rtt_ms", "RTT"), ("avg_ms", "avg"), ("tcp_connect_ms", "TCP"),
        ("tls_handshake_ms", "TLS"), ("query_rtt_ms", "DNS"),
        ("ping_rtt_ms", "WS"), ("request_rtt_ms", "HTTP/3"),
        ("quic_connect_ms", "QUIC"), ("connect_ms", "connect"),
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


def browser_capabilities(*, agent_available: bool) -> dict[str, Any]:
    """Describe browser-safe coverage separately from raw OS networking APIs."""
    browser = [
        "https",
        "dns_over_https",
        "websocket",
        "cdn_asset",
        "statuspage_api",
    ]
    return {
        "browser": browser,
        "unavailable_in_browser": [
            "raw_tcp",
            "udp",
            "icmp",
            "route_trace",
            "tls_certificate_metadata",
            "local_interface_and_route_table",
        ],
        "full_network_diagnostics": bool(agent_available),
        "mode": "local-agent" if agent_available else "browser",
    }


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



class BackgroundTelemetryMonitor:
    """Collect Discord telemetry continuously, independent of browser activity."""

    def __init__(self, data_dir: str | os.PathLike[str], *, interval_seconds: int = 30,
                 collector: Any = collect_telemetry) -> None:
        if isinstance(interval_seconds, bool) or interval_seconds < 5:
            raise ValueError("interval_seconds must be at least 5")
        self.data_dir = Path(data_dir).expanduser()
        self.interval_seconds = int(interval_seconds)
        self.collector = collector
        self._stop_event = threading.Event()
        self._ready_event = threading.Event()
        self._lock = threading.Lock()
        self._latest: dict[str, Any] | None = None
        self._last_error: str | None = None
        self._last_sample_at: str | None = None
        self._thread = threading.Thread(
            target=self._run, name="discord-api-trace-telemetry", daemon=True
        )

    def start(self) -> None:
        if not self._thread.is_alive():
            self._thread.start()

    def _run(self) -> None:
        while not self._stop_event.is_set():
            try:
                result = self.collector(str(self.data_dir))
                with self._lock:
                    self._latest = result
                    self._last_sample_at = str(result.get("timestamp") or "")
                    self._last_error = None
            except Exception as exc:
                with self._lock:
                    self._last_error = f"{type(exc).__name__}: {str(exc)[:240]}"
                logger.exception("Background Discord telemetry cycle failed")
            finally:
                self._ready_event.set()
            if self._stop_event.wait(self.interval_seconds):
                break

    def snapshot(self, *, wait_seconds: float = 0.0) -> dict[str, Any] | None:
        if wait_seconds > 0:
            self._ready_event.wait(wait_seconds)
        with self._lock:
            if self._latest is not None:
                return dict(self._latest)
        try:
            cached = StateStore(self.data_dir / "state.json").load().get("telemetry_latest")
            return dict(cached) if isinstance(cached, dict) and cached else None
        except (OSError, ValueError):
            return None

    def health(self) -> dict[str, Any]:
        with self._lock:
            return {
                "enabled": True,
                "running": self._thread.is_alive() and not self._stop_event.is_set(),
                "interval_seconds": self.interval_seconds,
                "last_sample_at": self._last_sample_at,
                "last_error": self._last_error,
            }

    def stop(self) -> None:
        self._stop_event.set()

    def join(self, timeout: float | None = None) -> None:
        if self._thread.is_alive():
            self._thread.join(timeout)


def read_dashboard_logs(data_dir: str | os.PathLike[str], *, limit: int = 120) -> dict[str, Any]:
    """Return bounded recent monitor logs and persisted Discord events for the UI."""
    root = Path(data_dir).expanduser()
    log_path = root / "logs" / "monitor.log"
    log_records: list[dict[str, Any]] = []
    if log_path.is_file():
        try:
            lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-limit:]
        except OSError:
            lines = []
        for line in lines:
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                record = {"message": line, "level": "INFO", "logger": "monitor"}
            if not isinstance(record, dict):
                continue
            log_records.append({
                "timestamp": record.get("timestamp"),
                "level": str(record.get("level") or "INFO").upper(),
                "source": str(record.get("logger") or "monitor"),
                "message": str(record.get("message") or ""),
                "exception": record.get("exception"),
                "raw": line,
            })
    try:
        state = StateStore(root / "state.json").load()
        events = [item for item in state.get("events", []) if isinstance(item, dict)][:limit]
    except (OSError, ValueError):
        events = []
    return {"logs": log_records, "events": events, "limit": limit}

class RequestMetrics:
    """Bounded, privacy-preserving metrics for the loopback control plane."""

    KNOWN_ROUTES = frozenset({
        "/", "/api/v1/health", "/healthz", "/api/v1/telemetry",
        "/api/v1/logs", "/api/v1/capabilities", "/api/v1/diagnostics",
        "/api/v1/shutdown", "/api/v1/api/overview", "/api/v1/api/endpoints",
        "/api/v1/api/history", "/api/v1/api/observe", "/api/v1/server/metrics", "/metrics",
    })

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._requests = 0
        self._rejected = 0
        self._in_flight = 0
        self._status_counts: dict[str, int] = defaultdict(int)
        self._route_counts: dict[str, int] = defaultdict(int)
        self._method_counts: dict[str, int] = defaultdict(int)
        self._latencies: deque[float] = deque(maxlen=512)
        self._last_request_at: str | None = None

    @classmethod
    def _safe_route(cls, path: str) -> str:
        value = urlsplit(path).path or "/"
        if value in cls.KNOWN_ROUTES:
            return value
        return "/assets"

    def begin(self) -> None:
        with self._lock:
            self._in_flight += 1

    def reject(self) -> None:
        with self._lock:
            self._rejected += 1

    def finish(self, method: str, path: str, status: int, duration_ms: float) -> None:
        from datetime import datetime, timezone

        route = self._safe_route(path)
        with self._lock:
            self._in_flight = max(0, self._in_flight - 1)
            self._requests += 1
            self._status_counts[str(status // 100) + "xx"] += 1
            self._route_counts[route] += 1
            safe_method = method.upper() if method.upper() in {"GET", "HEAD", "POST"} else "OTHER"
            self._method_counts[safe_method] += 1
            self._latencies.append(max(0.0, float(duration_ms)))
            self._last_request_at = datetime.now(timezone.utc).isoformat(timespec="seconds")

    @staticmethod
    def _percentile(samples: list[float], percentile: float) -> float | None:
        if not samples:
            return None
        ordered = sorted(samples)
        index = min(len(ordered) - 1, max(0, math.ceil((len(ordered) - 1) * percentile)))
        return round(ordered[index], 2)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            samples = list(self._latencies)
            return {
                "requests_total": self._requests,
                "requests_rejected": self._rejected,
                "requests_in_flight": self._in_flight,
                "status_classes": dict(self._status_counts),
                "methods": dict(self._method_counts),
                "routes": [
                    {"route": route, "requests": count}
                    for route, count in sorted(self._route_counts.items(), key=lambda item: (-item[1], item[0]))
                ],
                "duration_ms": {
                    "samples": len(samples),
                    "p50": self._percentile(samples, 0.50),
                    "p95": self._percentile(samples, 0.95),
                    "max": round(max(samples), 2) if samples else None,
                },
                "last_request_at": self._last_request_at,
                "privacy": "route allowlist only; no client IPs, query strings, headers or request bodies",
            }

    def prometheus_text(self, *, api_observation: dict[str, Any] | None = None) -> str:
        """Render bounded local control-plane metrics in Prometheus text format."""
        snapshot = self.snapshot()
        lines = [
            "# HELP discord_api_trace_local_http_requests_total Completed local dashboard HTTP requests.",
            "# TYPE discord_api_trace_local_http_requests_total counter",
            f"discord_api_trace_local_http_requests_total {snapshot['requests_total']}",
            "# HELP discord_api_trace_local_http_requests_rejected_total Requests rejected by the bounded worker pool.",
            "# TYPE discord_api_trace_local_http_requests_rejected_total counter",
            f"discord_api_trace_local_http_requests_rejected_total {snapshot['requests_rejected']}",
            "# HELP discord_api_trace_local_http_requests_in_flight Current local dashboard handlers.",
            "# TYPE discord_api_trace_local_http_requests_in_flight gauge",
            f"discord_api_trace_local_http_requests_in_flight {snapshot['requests_in_flight']}",
            "# HELP discord_api_trace_local_http_request_duration_ms Rolling request-duration quantiles from the last 512 requests.",
            "# TYPE discord_api_trace_local_http_request_duration_ms gauge",
            "# HELP discord_api_trace_local_http_requests_by_method Completed local dashboard requests by method.",
            "# TYPE discord_api_trace_local_http_requests_by_method counter",
            "# HELP discord_api_trace_local_http_responses_by_status_class Completed local dashboard responses by HTTP status class.",
            "# TYPE discord_api_trace_local_http_responses_by_status_class counter",
            "# HELP discord_api_trace_local_http_requests_by_route Completed local dashboard requests by normalized route.",
            "# TYPE discord_api_trace_local_http_requests_by_route counter",
        ]
        for quantile, key in (("0.5", "p50"), ("0.95", "p95")):
            value = snapshot["duration_ms"].get(key)
            if isinstance(value, (int, float)):
                lines.append(
                    f'discord_api_trace_local_http_request_duration_ms{{quantile="{quantile}"}} {value}'
                )
        maximum = snapshot["duration_ms"].get("max")
        if isinstance(maximum, (int, float)):
            lines.append(
                f'discord_api_trace_local_http_request_duration_ms{{quantile="1"}} {maximum}'
            )
        for method, count in sorted(snapshot["methods"].items()):
            lines.append(
                f'discord_api_trace_local_http_requests_by_method{{method="{method}"}} {count}'
            )
        for status_class, count in sorted(snapshot["status_classes"].items()):
            lines.append(
                f'discord_api_trace_local_http_responses_by_status_class{{class="{status_class}"}} {count}'
            )
        for item in snapshot["routes"]:
            route = str(item["route"]).replace("\\", "\\\\").replace('"', '\\"')
            lines.append(
                f'discord_api_trace_local_http_requests_by_route{{route="{route}"}} {item["requests"]}'
            )

        if isinstance(api_observation, dict):
            probes = api_observation.get("probes")
            probe = probes[0] if isinstance(probes, list) and probes and isinstance(probes[0], dict) else {}
            status = str(probe.get("status") or "").casefold()
            safe_statuses = {"up", "degraded", "down", "unavailable"}
            if status in safe_statuses:
                lines.extend([
                    "# HELP discord_api_trace_discord_api_gateway_available Whether the public Discord Gateway discovery endpoint returned a valid URL.",
                    "# TYPE discord_api_trace_discord_api_gateway_available gauge",
                    f"discord_api_trace_discord_api_gateway_available {1 if status == 'up' else 0}",
                    "# HELP discord_api_trace_discord_api_gateway_status Current classified result of the public Discord Gateway discovery request.",
                    "# TYPE discord_api_trace_discord_api_gateway_status gauge",
                ])
                for candidate in sorted(safe_statuses):
                    lines.append(
                        f'discord_api_trace_discord_api_gateway_status{{status="{candidate}"}} {1 if status == candidate else 0}'
                    )
            http_status = probe.get("http_status")
            if isinstance(http_status, int) and not isinstance(http_status, bool) and 100 <= http_status <= 599:
                lines.extend([
                    "# HELP discord_api_trace_discord_api_gateway_http_status_code Most recent HTTP response status code from Discord GET /api/v10/gateway.",
                    "# TYPE discord_api_trace_discord_api_gateway_http_status_code gauge",
                    f"discord_api_trace_discord_api_gateway_http_status_code {http_status}",
                ])
            duration = probe.get("duration_ms")
            if isinstance(duration, (int, float)) and not isinstance(duration, bool) and math.isfinite(float(duration)) and duration >= 0:
                lines.extend([
                    "# HELP discord_api_trace_discord_api_gateway_request_duration_ms Most recent local duration for Discord GET /api/v10/gateway.",
                    "# TYPE discord_api_trace_discord_api_gateway_request_duration_ms gauge",
                    f"discord_api_trace_discord_api_gateway_request_duration_ms {float(duration):.2f}",
                ])
            rate = probe.get("rate_limit") or {}
            for key, metric in (("remaining", "discord_api_trace_discord_api_gateway_rate_limit_remaining"),
                                ("limit", "discord_api_trace_discord_api_gateway_rate_limit_limit")):
                value = rate.get(key) if isinstance(rate, dict) else None
                if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                    lines.extend([
                        f"# HELP {metric} Last observed Discord rate-limit {key} value for GET /api/v10/gateway.",
                        f"# TYPE {metric} gauge",
                        f"{metric} {value}",
                    ])
            changes = api_observation.get("changes")
            changes = changes if isinstance(changes, dict) else {}
            routes = changes.get("routes")
            routes = routes if isinstance(routes, dict) else {}
            components = changes.get("components")
            components = components if isinstance(components, dict) else {}
            for section, metrics in (("routes", routes), ("components", components)):
                for change in ("added", "removed", "changed"):
                    value = metrics.get(change + "_count") if isinstance(metrics, dict) else None
                    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                        metric = f"discord_api_trace_openapi_{section}_{change}"
                        lines.extend([
                            f"# HELP {metric} Latest observed OpenAPI {section} {change} count.",
                            f"# TYPE {metric} gauge",
                            f"{metric} {value}",
                        ])
            if isinstance(changes, dict):
                lines.extend([
                    "# HELP discord_api_trace_openapi_version_changed Whether the latest observation detected an API version change.",
                    "# TYPE discord_api_trace_openapi_version_changed gauge",
                    f"discord_api_trace_openapi_version_changed {1 if changes.get('api_version_changed') else 0}",
                ])
            api_version = str(api_observation.get("api_version") or "")
            if api_version and len(api_version) <= 32 and all(
                char.isascii() and (char.isalnum() or char in "._-") for char in api_version
            ):
                lines.extend([
                    "# HELP discord_api_trace_openapi_version_info Current stable Discord OpenAPI version.",
                    "# TYPE discord_api_trace_openapi_version_info gauge",
                    f'discord_api_trace_openapi_version_info{{version="{api_version}"}} 1',
                ])
        return "\n".join(lines) + "\n"


def make_server(
    data_dir: str | os.PathLike[str] | None = None,
    *,
    port: int = 0,
) -> ThreadingHTTPServer:
    """Create an HTTP server that can only bind to the local IPv4 loopback."""
    resolved_data_dir = Path(data_dir).expanduser() if data_dir is not None else _default_data_dir()
    resolved_data_dir.mkdir(parents=True, exist_ok=True)

    class DashboardServer(ThreadingHTTPServer):
        daemon_threads = True
        allow_reuse_address = True
        block_on_close = False
        request_queue_size = 128
        MAX_WORKERS = 32
        API_OBSERVER_COOLDOWN_SECONDS = 60.0

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self._request_slots = threading.BoundedSemaphore(self.MAX_WORKERS)
            self.request_metrics = RequestMetrics()
            self.api_observer_lock = threading.Lock()
            self.api_observer_last_started = 0.0
            super().__init__(*args, **kwargs)

        def process_request(self, request: Any, client_address: Any) -> None:
            if not self._request_slots.acquire(blocking=False):
                self.request_metrics.reject()
                try:
                    request.sendall(
                        b"HTTP/1.1 503 Service Unavailable\r\n"
                        b"Content-Length: 0\r\nConnection: close\r\nRetry-After: 1\r\n\r\n"
                    )
                except OSError:
                    pass
                self.shutdown_request(request)
                return
            try:
                super().process_request(request, client_address)
            except BaseException:
                self._request_slots.release()
                raise

        def process_request_thread(self, request: Any, client_address: Any) -> None:
            try:
                super().process_request_thread(request, client_address)
            finally:
                self._request_slots.release()

    class DashboardHandler(BaseHTTPRequestHandler):
        server_version = "DiscordAPITrace"
        sys_version = ""
        protocol_version = "HTTP/1.1"

        def setup(self) -> None:
            super().setup()
            self.connection.settimeout(10.0)

        def log_message(self, fmt: str, *args: Any) -> None:
            # Do not log client addresses or arbitrary request paths.
            logger.debug("dashboard HTTP request completed: %s", fmt.split(" ", 1)[0] if fmt else "request")

        def _run_recorded(self, method: str, handler: Any) -> None:
            started = perf_counter()
            self._request_status = 500
            metrics = self.server.request_metrics
            metrics.begin()
            try:
                handler()
            finally:
                metrics.finish(
                    method,
                    self.path,
                    int(getattr(self, "_request_status", 500)),
                    (perf_counter() - started) * 1000.0,
                )

        def _send_bytes(
            self,
            body: bytes,
            *,
            status: int = 200,
            content_type: str = "application/octet-stream",
            cache_control: str = "no-store",
            etag: str | None = None,
        ) -> None:
            self._request_status = status
            content_encoding: str | None = None
            media_type = content_type.split(";", 1)[0].strip().casefold()
            compressible = (
                media_type.startswith("text/")
                or media_type in {
                    "application/json",
                    "application/javascript",
                    "application/manifest+json",
                    "image/svg+xml",
                }
            )
            accepts_gzip = False
            for token in self.headers.get("Accept-Encoding", "").split(","):
                parts = [part.strip() for part in token.split(";")]
                if not parts or parts[0].casefold() != "gzip":
                    continue
                quality = 1.0
                for parameter in parts[1:]:
                    key, separator, value = parameter.partition("=")
                    if separator and key.strip().casefold() == "q":
                        try:
                            quality = float(value.strip())
                        except ValueError:
                            quality = 0.0
                accepts_gzip = quality > 0
                break
            if len(body) >= 512 and compressible and accepts_gzip:
                compressed = gzip.compress(body, compresslevel=5, mtime=0)
                if len(compressed) < len(body):
                    body = compressed
                    content_encoding = "gzip"
                    if etag:
                        etag = etag[:-1] + "-gzip" + '"' if etag.endswith('"') else etag + "-gzip"

            try:
                if etag:
                    requested_tags = {
                        item.strip()
                        for item in self.headers.get("If-None-Match", "").split(",")
                    }
                    if "*" in requested_tags or etag in requested_tags:
                        self._request_status = 304
                        self.send_response(304)
                        self.send_header("ETag", etag)
                        self.send_header("Cache-Control", cache_control)
                        self.send_header("Vary", "Accept-Encoding")
                        self.end_headers()
                        return

                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", cache_control)
                self.send_header("Vary", "Accept-Encoding")
                if etag:
                    self.send_header("ETag", etag)
                if content_encoding:
                    self.send_header("Content-Encoding", content_encoding)
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
                self.send_header("X-Frame-Options", "DENY")
                self.send_header(
                    "Content-Security-Policy",
                    "default-src 'self'; connect-src 'self' https: wss:; "
                    "img-src 'self' data: https:; style-src 'self'; script-src 'self'; "
                    "manifest-src 'self'; worker-src 'self'; object-src 'none'; "
                    "base-uri 'self'; frame-ancestors 'none'",
                )
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)
            except OSError as exc:
                if not _is_client_disconnect(exc):
                    raise
                self.close_connection = True
                logger.debug("Dashboard client disconnected before response completed: %s", exc)

        def _send_json(self, payload: dict[str, Any], *, status: int = 200) -> None:
            body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8")
            self._send_bytes(body, status=status, content_type="application/json; charset=utf-8")

        def _json_error(self, message: str, *, status: int) -> None:
            self._send_json({"error": message, "status": status}, status=status)

        def _host_is_local(self) -> bool:
            try:
                from ipaddress import ip_address

                if not ip_address(self.client_address[0]).is_loopback:
                    return False
            except (ValueError, IndexError):
                return False
            host = self.headers.get("Host", "")
            parsed = urlsplit(f"http://{host}")
            if parsed.hostname not in {"127.0.0.1", "localhost"}:
                return False
            try:
                return parsed.port == self.server.server_port
            except ValueError:
                return False

        def _origin_is_same(self) -> bool:
            origin = self.headers.get("Origin")
            if not origin:
                return True
            host = self.headers.get("Host", "")
            return origin.rstrip("/") == f"http://{host}".rstrip("/")

        def _authorized_local(self, *, check_origin: bool = True) -> bool:
            return self._host_is_local() and (not check_origin or self._origin_is_same())

        def do_GET(self) -> None:
            self._run_recorded("GET", self._handle_get)

        def _handle_get(self) -> None:
            if not self._authorized_local():
                self._json_error("The local dashboard accepts same-origin loopback requests only.", status=403)
                return
            path = unquote(urlsplit(self.path).path)
            if path in {"/api/v1/health", "/healthz"}:
                self._send_json({
                    "status": "ok",
                    "version": __version__,
                    "mode": "local-agent",
                    "bind": "127.0.0.1",
                    "full_network_diagnostics": True,
                    "capabilities": browser_capabilities(agent_available=True),
                    "connection": {"proxy": proxy_configuration_summary()},
                    "data_dir": str(resolved_data_dir),
                    "monitor": (
                        self.server.telemetry_worker.health()
                        if getattr(self.server, "telemetry_worker", None)
                        else {"enabled": False, "running": False}
                    ),
                })
                return
            if path == "/api/v1/telemetry":
                try:
                    worker = getattr(self.server, "telemetry_worker", None)
                    result = worker.snapshot(wait_seconds=2.0) if worker else None
                    if result is None and worker is None:
                        result = collect_telemetry(str(resolved_data_dir))
                    if result is None:
                        result = {
                            "version": __version__, "timestamp": None, "overall": "checking",
                            "vantage": "local", "probes": [], "status_page": None,
                            "status_history": {}, "errors": [], "new_events": [],
                        }
                    self._send_json(result)
                except Exception as exc:
                    logger.exception("Desktop telemetry request failed")
                    self._json_error(f"Telemetry collection failed: {type(exc).__name__}: {str(exc)[:240]}", status=502)
                return
            if path == "/api/v1/api/overview":
                try:
                    catalog = read_api_catalog(resolved_data_dir)
                    if catalog is None:
                        self._json_error("The API catalogue is not cached yet. Run 'discord-api-trace api sync'.", status=503)
                        return
                    observer = read_api_observer_state(resolved_data_dir)
                    inventory = build_api_inventory(catalog)
                    query = parse_qs(urlsplit(self.path).query)
                    search = str((query.get("q") or [""])[0])[:120].casefold()
                    if search:
                        inventory = [
                            item for item in inventory
                            if any(search in str(item.get(key, "")).casefold()
                                   for key in ("source", "method", "path", "operation_id", "summary", "probe_reason"))
                        ]
                    raw_limit = str((query.get("limit") or ["300"])[0])
                    try:
                        limit = max(1, min(500, int(raw_limit)))
                    except ValueError:
                        limit = 300
                    self._send_json({
                        "surface": summarize_api_surface(catalog),
                        "endpoint_count": len(inventory),
                        "endpoints": inventory[:limit],
                        "latest": observer.get("latest"),
                        "history": observer.get("history", [])[-20:],
                    })
                except Exception as exc:
                    logger.exception("API observatory catalogue read failed")
                    self._json_error(f"API observatory unavailable: {type(exc).__name__}: {str(exc)[:160]}", status=503)
                return
            if path == "/api/v1/api/endpoints":
                try:
                    catalog = read_api_catalog(resolved_data_dir)
                    if catalog is None:
                        self._json_error("The API catalogue is not cached yet. Run 'discord-api-trace api sync'.", status=503)
                        return
                    query = parse_qs(urlsplit(self.path).query)
                    search = str((query.get("q") or [""])[0])[:120].casefold()
                    show_all = str((query.get("show_all") or ["0"])[0]).casefold() in {"1", "true", "yes"}
                    inventory = build_api_inventory(catalog)
                    if not show_all:
                        inventory = [item for item in inventory if item["probe_policy"] == "allowlisted_public_get"]
                    if search:
                        inventory = [
                            item for item in inventory
                            if any(search in str(item.get(key, "")).casefold()
                                   for key in ("source", "method", "path", "operation_id", "summary", "probe_reason"))
                        ]
                    try:
                        limit = max(1, min(500, int((query.get("limit") or ["100"])[0])))
                    except ValueError:
                        limit = 100
                    self._send_json({"count": len(inventory), "endpoints": inventory[:limit]})
                except Exception as exc:
                    logger.exception("API endpoint inventory request failed")
                    self._json_error(f"Endpoint inventory unavailable: {type(exc).__name__}: {str(exc)[:160]}", status=503)
                return
            if path == "/api/v1/api/history":
                try:
                    observer = read_api_observer_state(resolved_data_dir)
                    self._send_json({
                        "latest": observer.get("latest"),
                        "history": observer.get("history", [])[-100:],
                    })
                except Exception as exc:
                    logger.exception("API observatory history read failed")
                    self._json_error(f"API history unavailable: {type(exc).__name__}: {str(exc)[:160]}", status=500)
                return
            if path == "/metrics":
                try:
                    api_observation = read_api_observer_state(resolved_data_dir).get("latest")
                except Exception:
                    api_observation = None
                self._send_bytes(
                    self.server.request_metrics.prometheus_text(
                        api_observation=api_observation
                    ).encode("utf-8"),
                    content_type="text/plain; version=0.0.4; charset=utf-8",
                )
                return
            if path == "/api/v1/server/metrics":
                self._send_json(self.server.request_metrics.snapshot())
                return

            if path == "/api/v1/logs":
                try:
                    self._send_json(read_dashboard_logs(resolved_data_dir))
                except Exception as exc:
                    logger.exception("Dashboard activity log read failed")
                    self._json_error(f"Log retrieval failed: {type(exc).__name__}: {str(exc)[:200]}", status=500)
                return
            if path == "/api/v1/capabilities":
                self._send_json(browser_capabilities(agent_available=True))
                return

            relative = "index.html" if path in {"", "/"} else path.lstrip("/")
            target = (WEB_ROOT / relative).resolve()
            try:
                target.relative_to(WEB_ROOT.resolve())
            except ValueError:
                self._json_error("Requested path is outside the dashboard asset directory.", status=404)
                return
            if not target.is_file():
                self._json_error("Dashboard asset not found.", status=404)
                return
            content_type, _encoding = mimetypes.guess_type(str(target))
            if target.name == "manifest.webmanifest":
                content_type = "application/manifest+json"
            if target.suffix == ".js":
                content_type = "text/javascript"
            cache = "no-cache" if target.name in {"index.html", "app.js", "sw.js", "manifest.webmanifest"} else "public, max-age=3600"
            try:
                stat = target.stat()
                body, etag = _read_dashboard_asset(str(target), stat.st_mtime_ns, stat.st_size)
            except OSError:
                self._json_error("Dashboard asset could not be read.", status=500)
                return
            self._send_bytes(
                body,
                content_type=f"{content_type or 'application/octet-stream'}; charset=utf-8",
                cache_control=cache,
                etag=etag,
            )

        def do_HEAD(self) -> None:
            self._run_recorded("HEAD", self._handle_get)

        def do_POST(self) -> None:
            self._run_recorded("POST", self._handle_post)

        def _handle_post(self) -> None:
            if not self._authorized_local():
                self._json_error("The local dashboard accepts same-origin loopback requests only.", status=403)
                return
            path = urlsplit(self.path).path
            if path == "/api/v1/shutdown":
                self._send_json({"status": "shutting_down"})
                worker = getattr(self.server, "telemetry_worker", None)
                if worker:
                    worker.stop()
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return
            if path not in {"/api/v1/diagnostics", "/api/v1/api/observe"}:
                self._json_error("Unknown API endpoint.", status=404)
                return
            content_type = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
            if content_type != "application/json":
                self._json_error("Content-Type must be application/json.", status=415)
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self._json_error("Invalid Content-Length.", status=400)
                return
            if not 1 <= size <= MAX_REQUEST_BYTES:
                self._json_error("Request body must be between 1 byte and 16 KiB.", status=413)
                return
            try:
                request = json.loads(self.rfile.read(size).decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._json_error("Request body must be valid UTF-8 JSON.", status=400)
                return
            if not isinstance(request, dict):
                self._json_error("Request body must be a JSON object.", status=400)
                return
            if path == "/api/v1/api/observe":
                timeout = request.get("timeout", 8.0)
                refresh_catalog = request.get("refresh_catalog", False)
                if not isinstance(refresh_catalog, bool):
                    self._json_error("refresh_catalog must be a boolean.", status=400)
                    return
                if (
                    isinstance(timeout, bool) or not isinstance(timeout, (int, float))
                    or not math.isfinite(timeout) or not 1.0 <= timeout <= 20.0
                ):
                    self._json_error("API observer timeout must be between 1 and 20 seconds.", status=400)
                    return
                if not self.server.api_observer_lock.acquire(blocking=False):
                    self._json_error("An API observation is already running.", status=409)
                    return
                try:
                    elapsed = perf_counter() - self.server.api_observer_last_started
                    remaining = self.server.API_OBSERVER_COOLDOWN_SECONDS - elapsed
                    if self.server.api_observer_last_started and remaining > 0:
                        self._json_error(
                            f"API observation cooldown is active; retry in {math.ceil(remaining)} seconds.",
                            status=429,
                        )
                        return
                    self.server.api_observer_last_started = perf_counter()
                    try:
                        catalog = (
                            sync_api_catalog(resolved_data_dir)
                            if refresh_catalog
                            else read_api_catalog(resolved_data_dir)
                        )
                        if catalog is None:
                            self._json_error("The API catalogue is not cached yet. Run 'discord-api-trace api sync'.", status=503)
                            return
                        result = run_api_observation(resolved_data_dir, catalog, timeout=float(timeout))
                        self._send_json(result)
                    except Exception as exc:
                        logger.exception("API observer request failed")
                        self._json_error(f"API observation failed: {type(exc).__name__}", status=502)
                finally:
                    self.server.api_observer_lock.release()
                return
            host = request.get("host", "discord.com")
            timeout = request.get("timeout", 3.0)
            samples = request.get("samples", 3)
            if (
                not isinstance(host, str) or not host.strip()
                or len(host) > 253
                or any(char.isspace() for char in host)
                or any(char in host for char in "/?#")
            ):
                self._json_error("Host must be a hostname or IP address, not a URL.", status=400)
                return
            if (
                isinstance(timeout, bool) or not isinstance(timeout, (int, float))
                or not math.isfinite(timeout) or not 0.2 <= timeout <= 30
            ):
                self._json_error("Timeout must be finite and between 0.2 and 30 seconds.", status=400)
                return
            if isinstance(samples, bool) or not isinstance(samples, int) or not 1 <= samples <= 10:
                self._json_error("Samples must be an integer between 1 and 10.", status=400)
                return
            try:
                result = run_network_diagnostics(host, timeout=float(timeout), samples=samples)
                self._send_json(result)
            except Exception as exc:
                logger.exception("Network diagnostics request failed")
                self._json_error(f"Network diagnostics failed: {type(exc).__name__}: {str(exc)[:240]}", status=502)

    server = DashboardServer(("127.0.0.1", port), DashboardHandler)
    server.dashboard_data_dir = resolved_data_dir  # type: ignore[attr-defined]
    return server


def _open_dashboard_window(url: str) -> bool:
    """Prefer a browser app window, with a portable default-browser fallback."""
    candidates: list[list[str]] = []
    if sys.platform == "win32":
        for name in ("msedge.exe", "chrome.exe", "brave.exe"):
            executable = shutil.which(name)
            if executable:
                candidates.append([executable, f"--app={url}", "--new-window"])
    elif sys.platform == "darwin":
        for app in ("Google Chrome", "Microsoft Edge", "Brave Browser"):
            app_path = f"/Applications/{app}.app"
            if Path(app_path).exists():
                candidates.append(["open", "-na", app_path, "--args", f"--app={url}", "--new-window"])
                break
    else:
        for name in ("microsoft-edge", "google-chrome", "chromium", "chromium-browser", "brave-browser"):
            executable = shutil.which(name)
            if executable:
                candidates.append([executable, f"--app={url}", "--new-window"])
                break
    for command in candidates:
        try:
            subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=os.name != "nt",
            )
            return True
        except OSError:
            logger.debug("Could not launch browser app command: %s", command[0], exc_info=True)
    try:
        return bool(webbrowser.open(url, new=1, autoraise=True))
    except Exception:
        logger.exception("The default browser could not be opened")
        return False


def main() -> int:
    """Start the loopback agent and open the cross-platform PWA dashboard."""
    data_dir = _default_data_dir()
    try:
        configure_logging(
            level="INFO",
            log_file=data_dir / "logs" / "monitor.log",
            console_output=False,
        )
    except OSError:
        logging.basicConfig(level=logging.INFO)

    if not (WEB_ROOT / "index.html").is_file():
        logger.error("Packaged PWA dashboard assets are missing: %s", WEB_ROOT)
        return 2

    try:
        server = make_server(data_dir)
    except OSError:
        logger.exception("Could not start the local Discord API Trace agent")
        return 2

    monitor = BackgroundTelemetryMonitor(data_dir, interval_seconds=30)
    server.telemetry_worker = monitor  # type: ignore[attr-defined]
    monitor.start()

    server_thread = threading.Thread(
        target=server.serve_forever,
        name="discord-api-trace-local-agent",
        daemon=True,
    )
    server_thread.start()
    url = f"http://127.0.0.1:{server.server_port}/"
    logger.info("Local dashboard agent listening on loopback port %s", server.server_port)
    opened = _open_dashboard_window(url)
    if not opened:
        logger.error("The browser could not be opened automatically. Dashboard URL: %s", url)
    try:
        server_thread.join()
    except KeyboardInterrupt:
        logger.info("Stopping the local dashboard agent")
    finally:
        monitor.stop()
        monitor.join(timeout=5)
        server.shutdown()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
