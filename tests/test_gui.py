import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

import discord_api_trace.gui as gui
from discord_api_trace.gui import (
    browser_capabilities,
    dashboard_probe_row,
    diagnostic_probe_row,
    make_server,
)


def test_dashboard_probe_row_tolerates_missing_nested_metrics():
    row = dashboard_probe_row({
        "label": "Discord API",
        "status": "up",
        "http_status": 200,
        "latency_ms": 24.5,
        "dns": {"addresses": ["203.0.113.10", "2001:db8::10"]},
        "tls": {"version": "TLSv1.3", "days_remaining": 30},
    })

    assert row == (
        "Discord API", "UP", "200", "24.50 ms", "—", "—", "2", "TLSv1.3 · 30d",
    )


def test_diagnostic_probe_row_summarizes_transport_and_route_details():
    row = diagnostic_probe_row({
        "name": "Route trace",
        "protocol": "PATH",
        "status": "degraded",
        "hop_count": 3,
        "responding_hops": 2,
        "path_mtu_bytes": 1420,
        "hops": [
            {"hop": 1, "address": "192.0.2.1", "avg_rtt_ms": 1.25},
            {"hop": 2, "address": None, "avg_rtt_ms": None},
            {"hop": 3, "address": "203.0.113.8", "avg_rtt_ms": 8.5},
        ],
    })

    assert row[0:3] == ("Route trace", "PATH", "DEGRADED")
    assert "3 hops" in row[3]
    assert "PMTU 1420 B" in row[3]
    assert "1:192.0.2.1 1.25ms" in row[3]
    assert "2:*" in row[3]
    assert "3:203.0.113.8 8.50ms" in row[3]


def test_diagnostic_probe_row_surfaces_optional_and_failure_reasons():
    unavailable = diagnostic_probe_row({
        "name": "DNS over QUIC",
        "protocol": "DNS/QUIC",
        "status": "unavailable",
        "reason": "Install optional QUIC support",
    })
    failed = diagnostic_probe_row({
        "name": "TLS handshake",
        "protocol": "TLS",
        "status": "down",
        "error": "certificate verification failed",
    })

    assert unavailable[2] == "UNAVAILABLE"
    assert "Install optional QUIC support" in unavailable[3]
    assert failed[2] == "DOWN"
    assert "certificate verification failed" in failed[3]


def _server_url(server):
    return f"http://127.0.0.1:{server.server_port}"


def _start_server(server):
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return thread


def test_local_dashboard_api_binds_to_loopback_and_reports_runtime(tmp_path):
    server = make_server(data_dir=tmp_path, port=0)
    thread = _start_server(server)
    try:
        assert server.server_address[0] == "127.0.0.1"
        with urllib.request.urlopen(_server_url(server) + "/api/v1/health", timeout=3) as response:
            payload = json.loads(response.read().decode("utf-8"))

        assert payload["status"] == "ok"
        assert payload["mode"] == "local-agent"
        assert payload["full_network_diagnostics"] is True
        assert payload["bind"] == "127.0.0.1"
        assert payload["capabilities"]["full_network_diagnostics"] is True
        assert "raw_tcp" in payload["capabilities"]["unavailable_in_browser"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_local_dashboard_api_dispatches_telemetry_and_network_diagnostics(monkeypatch, tmp_path):
    telemetry = {"overall": "operational", "probes": [], "new_events": []}
    diagnostics = {
        "host": "discord.com",
        "summary": {"up": 1, "degraded": 0, "down": 0, "unavailable": 0},
        "probes": [{"name": "DNS", "protocol": "DNS/UDP", "status": "up"}],
    }
    observed = {}

    def fake_telemetry(path):
        observed["data_dir"] = path
        return telemetry

    def fake_diagnostics(host, **kwargs):
        observed["host"] = host
        observed.update(kwargs)
        return diagnostics

    monkeypatch.setattr(gui, "collect_telemetry", fake_telemetry)
    monkeypatch.setattr(gui, "run_network_diagnostics", fake_diagnostics)

    server = make_server(data_dir=tmp_path, port=0)
    thread = _start_server(server)
    try:
        with urllib.request.urlopen(_server_url(server) + "/api/v1/telemetry", timeout=3) as response:
            assert json.loads(response.read().decode("utf-8")) == telemetry

        request = urllib.request.Request(
            _server_url(server) + "/api/v1/diagnostics",
            data=json.dumps({"host": "gateway.discord.gg", "timeout": 2.5, "samples": 4}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=3) as response:
            result = json.loads(response.read().decode("utf-8"))

        assert result == diagnostics
        assert observed["data_dir"] == str(tmp_path)
        assert observed["host"] == "gateway.discord.gg"
        assert observed["timeout"] == 2.5
        assert observed["samples"] == 4
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_local_dashboard_api_rejects_cross_origin_post(tmp_path):
    server = make_server(data_dir=tmp_path, port=0)
    thread = _start_server(server)
    try:
        request = urllib.request.Request(
            _server_url(server) + "/api/v1/diagnostics",
            data=b'{"host":"discord.com"}',
            headers={
                "Content-Type": "application/json",
                "Origin": "https://attacker.example",
            },
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(request, timeout=3)
        assert error.value.code == 403
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_local_dashboard_api_rejects_invalid_diagnostic_inputs(tmp_path):
    server = make_server(data_dir=tmp_path, port=0)
    thread = _start_server(server)
    try:
        request = urllib.request.Request(
            _server_url(server) + "/api/v1/diagnostics",
            data=b'{"host":"https://discord.com","timeout":1000,"samples":999}',
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(request, timeout=3)
        assert error.value.code == 400
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_pwa_is_packaged_and_declares_installable_mobile_metadata():
    web_dir = Path(gui.__file__).resolve().parent / "web"
    html = (web_dir / "index.html").read_text(encoding="utf-8")
    manifest = json.loads((web_dir / "manifest.webmanifest").read_text(encoding="utf-8"))
    worker = (web_dir / "sw.js").read_text(encoding="utf-8")
    app_script = (web_dir / "app.js").read_text(encoding="utf-8")

    assert 'rel="manifest"' in html
    assert 'name' in manifest and manifest["name"] == "Discord API Trace"
    assert manifest["display"] == "standalone"
    assert {icon["sizes"] for icon in manifest["icons"] if icon["sizes"] != "any"} == {"192x192", "512x512"}
    assert manifest["start_url"] == "./"
    assert 'apple-mobile-web-app-capable' in html
    assert 'src="./app.js"' in html
    assert "serviceWorker.register" in app_script
    assert 'addEventListener("fetch"' in worker


def test_browser_capabilities_distinguish_web_checks_from_os_level_probes():
    browser = browser_capabilities(agent_available=False)
    agent = browser_capabilities(agent_available=True)

    assert "https" in browser["browser"]
    assert "dns_over_https" in browser["browser"]
    assert "websocket" in browser["browser"]
    assert "raw_tcp" in browser["unavailable_in_browser"]
    assert "icmp" in browser["unavailable_in_browser"]
    assert agent["full_network_diagnostics"] is True
    assert agent["browser"] == browser["browser"]


def test_desktop_launcher_does_not_import_tkinter():
    source = Path(gui.__file__).read_text(encoding="utf-8")
    assert "import tkinter" not in source
    assert "ThreadingHTTPServer" in source
    assert "webbrowser.open" in source
