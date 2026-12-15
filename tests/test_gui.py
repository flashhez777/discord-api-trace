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


@pytest.mark.parametrize(
    "error",
    [
        BrokenPipeError("browser closed the response"),
        ConnectionResetError("peer reset the connection"),
        ConnectionAbortedError("peer aborted the connection"),
        OSError(10053, "WSAECONNABORTED"),
        OSError(10054, "WSAECONNRESET"),
    ],
)
def test_dashboard_treats_peer_disconnects_as_normal_request_cancellation(error):
    assert gui._is_client_disconnect(error)


def test_dashboard_does_not_hide_unrelated_socket_errors():
    assert not gui._is_client_disconnect(OSError(10061, "connection refused"))
    assert not gui._is_client_disconnect(PermissionError("access denied"))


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


def test_background_monitor_collects_without_dashboard_requests_and_stops(tmp_path):
    sampled = threading.Event()
    calls = []

    def fake_collector(path):
        calls.append(path)
        sampled.set()
        return {"timestamp": "2026-12-11T12:00:00+00:00", "overall": "operational"}

    monitor = gui.BackgroundTelemetryMonitor(
        tmp_path, interval_seconds=5, collector=fake_collector
    )
    monitor.start()
    try:
        assert sampled.wait(2)
        assert monitor._ready_event.wait(2)
        assert monitor.snapshot() == {
            "timestamp": "2026-12-11T12:00:00+00:00",
            "overall": "operational",
        }
        assert calls == [str(tmp_path)]
        assert monitor.health()["running"] is True
    finally:
        monitor.stop()
        monitor.join(timeout=2)
    assert monitor.health()["running"] is False


def test_dashboard_logs_api_returns_recent_log_records_and_persisted_events(tmp_path):
    from discord_api_trace.state import StateStore

    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    (log_dir / "monitor.log").write_text(
        json.dumps({
            "timestamp": "2026-12-11T12:00:00+00:00",
            "level": "WARNING",
            "logger": "discord_api_trace.telemetry",
            "message": "Gateway handshake timed out",
        }) + "\n",
        encoding="utf-8",
    )
    event = {"id": "incident-1", "title": "Voice degraded", "detected_at": "2026-12-11T12:00:00+00:00"}
    store = StateStore(tmp_path / "state.json")
    state = store.load()
    state["events"] = [event]
    store.save(state)

    result = gui.read_dashboard_logs(tmp_path)

    assert result["logs"][0]["level"] == "WARNING"
    assert result["logs"][0]["source"] == "discord_api_trace.telemetry"
    assert result["logs"][0]["message"] == "Gateway handshake timed out"
    assert result["events"] == [event]

    server = make_server(data_dir=tmp_path, port=0)
    thread = _start_server(server)
    try:
        with urllib.request.urlopen(_server_url(server) + "/api/v1/logs", timeout=3) as response:
            api_result = json.loads(response.read().decode("utf-8"))
        assert api_result == result
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_health_endpoint_reports_on_demand_mode_without_background_worker(tmp_path):
    server = make_server(data_dir=tmp_path, port=0)
    thread = _start_server(server)
    try:
        with urllib.request.urlopen(_server_url(server) + "/api/v1/health", timeout=3) as response:
            payload = json.loads(response.read().decode("utf-8"))
        assert payload["monitor"] == {
            "enabled": False,
            "running": False,
            "mode": "on-demand",
        }
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_gui_main_does_not_start_background_telemetry_on_launch(monkeypatch, tmp_path):
    class FakeServer:
        server_port = 43123

        def serve_forever(self):
            return None

        def shutdown(self):
            return None

        def server_close(self):
            return None

    monkeypatch.setattr(gui, "_default_data_dir", lambda: tmp_path)
    monkeypatch.setattr(gui, "configure_logging", lambda **_kwargs: None)
    monkeypatch.setattr(gui, "make_server", lambda _data_dir: FakeServer())
    monkeypatch.setattr(gui, "_open_dashboard_window", lambda _url: True)

    def unexpected_monitor(*_args, **_kwargs):
        pytest.fail("GUI startup must not construct a background telemetry monitor")

    monkeypatch.setattr(gui, "BackgroundTelemetryMonitor", unexpected_monitor)
    assert gui.main() == 0


def test_health_endpoint_reports_background_monitor_state(tmp_path):
    server = make_server(data_dir=tmp_path, port=0)
    monitor = gui.BackgroundTelemetryMonitor(tmp_path, collector=lambda path: {})
    server.telemetry_worker = monitor
    monitor.start()
    thread = _start_server(server)
    try:
        with urllib.request.urlopen(_server_url(server) + "/api/v1/health", timeout=3) as response:
            payload = json.loads(response.read().decode("utf-8"))
        assert payload["monitor"]["enabled"] is True
        assert payload["monitor"]["interval_seconds"] == 30
    finally:
        monitor.stop()
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
        monitor.join(timeout=2)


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



def test_dashboard_overview_exposes_global_status_activity_and_drilldown():
    web_dir = Path(gui.__file__).resolve().parent / "web"
    html = (web_dir / "index.html").read_text(encoding="utf-8")
    app_script = (web_dir / "app.js").read_text(encoding="utf-8")

    assert 'id="global-status-groups"' in html
    assert 'id="global-status-components"' in html
    assert 'id="global-status-regions"' in html
    assert 'id="activity-rows"' in html
    assert 'id="detail-json"' in html
    assert 'data-help=' in html
    assert 'fetchJson("./api/v1/logs")' in app_script
    assert 'bindDetail(row' in app_script
    assert 'function renderGlobalStatus(page)' in app_script
    assert 'function showDetail(title, category, payload)' in app_script


def test_dashboard_labels_telemetry_as_on_demand_without_background_sampler():
    web_dir = Path(gui.__file__).resolve().parent / "web"
    app_script = (web_dir / "app.js").read_text(encoding="utf-8")

    assert '"on-demand · no startup sampler"' in app_script
    assert "no background sampler is started at sign-in" in app_script
    assert "Telemetry is collected on demand when you refresh" in app_script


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

def test_dashboard_http11_keepalive_gzip_and_etag_revalidation(tmp_path):
    import gzip
    import http.client

    server = make_server(data_dir=tmp_path, port=0)
    thread = _start_server(server)
    connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)
    try:
        connection.request("GET", "/index.html", headers={"Accept-Encoding": "gzip"})
        first = connection.getresponse()
        assert first.version == 11
        assert first.status == 200
        assert first.getheader("Content-Encoding") == "gzip"
        etag = first.getheader("ETag")
        assert etag
        page = gzip.decompress(first.read()).decode("utf-8")
        assert "Discord API Trace" in page

        connection.request(
            "GET",
            "/index.html",
            headers={"Accept-Encoding": "gzip", "If-None-Match": etag},
        )
        second = connection.getresponse()
        assert second.status == 304
        assert second.getheader("ETag") == etag
        assert second.read() == b""

        # Revalidate the versioned app bundle so HTTP caches cannot hold an
        # older script after the service worker cache namespace is upgraded.
        connection.request("GET", "/app.js")
        script = connection.getresponse()
        assert script.status == 200
        assert script.getheader("Cache-Control") == "no-cache"
        assert script.getheader("ETag")
        script.read()
    finally:
        connection.close()
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
