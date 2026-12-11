"""Cross-platform local web dashboard and loopback diagnostics agent.

The UI is a responsive installable PWA. Desktop platforms run this module as a
loopback-only local agent and open the dashboard in the user's browser. Mobile
PWA installs use browser-safe probes; raw sockets and ICMP remain OS-agent work.
"""
from __future__ import annotations

import json
import logging
import math
import mimetypes
import os
import shutil
import subprocess
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from . import __version__
from .diagnostics import run_network_diagnostics
from .logging_config import configure_logging
from .telemetry import collect_telemetry

logger = logging.getLogger("discord_api_trace.gui")
WEB_ROOT = Path(__file__).resolve().parent / "web"
MAX_REQUEST_BYTES = 16 * 1024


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

    class DashboardHandler(BaseHTTPRequestHandler):
        server_version = "DiscordAPITrace"
        sys_version = ""

        def log_message(self, fmt: str, *args: Any) -> None:
            logger.debug("dashboard HTTP %s - %s", self.address_string(), fmt % args)

        def _send_bytes(
            self,
            body: bytes,
            *,
            status: int = 200,
            content_type: str = "application/octet-stream",
            cache_control: str = "no-store",
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache_control)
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

        def _send_json(self, payload: dict[str, Any], *, status: int = 200) -> None:
            body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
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
            if not self._authorized_local():
                self._json_error("The local dashboard accepts same-origin loopback requests only.", status=403)
                return
            path = unquote(urlsplit(self.path).path)
            if path == "/api/v1/health":
                self._send_json({
                    "status": "ok",
                    "version": __version__,
                    "mode": "local-agent",
                    "bind": "127.0.0.1",
                    "full_network_diagnostics": True,
                    "capabilities": browser_capabilities(agent_available=True),
                    "data_dir": str(resolved_data_dir),
                })
                return
            if path == "/api/v1/telemetry":
                try:
                    result = collect_telemetry(str(resolved_data_dir))
                    self._send_json(result)
                except Exception as exc:
                    logger.exception("Desktop telemetry request failed")
                    self._json_error(f"Telemetry collection failed: {type(exc).__name__}: {str(exc)[:240]}", status=502)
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
            cache = "no-cache" if target.name in {"index.html", "sw.js", "manifest.webmanifest"} else "public, max-age=3600"
            try:
                body = target.read_bytes()
            except OSError:
                self._json_error("Dashboard asset could not be read.", status=500)
                return
            self._send_bytes(
                body,
                content_type=f"{content_type or 'application/octet-stream'}; charset=utf-8",
                cache_control=cache,
            )

        def do_HEAD(self) -> None:
            self.do_GET()

        def do_POST(self) -> None:
            if not self._authorized_local():
                self._json_error("The local dashboard accepts same-origin loopback requests only.", status=403)
                return
            path = urlsplit(self.path).path
            if path == "/api/v1/shutdown":
                self._send_json({"status": "shutting_down"})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return
            if path != "/api/v1/diagnostics":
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
        server.shutdown()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
