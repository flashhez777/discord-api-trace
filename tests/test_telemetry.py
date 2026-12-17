import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest

import discord_api_trace.telemetry as telemetry

from discord_api_trace.telemetry import (
    _gateway_uri,
    _overall_status,
    _probe_http,
    _status_history_due,
    _detect_status_events,
    _detect_status_history_events,
    HttpTarget,
    HTTP_TARGETS,
    collect_telemetry,
    parse_status_summary,
    summarize_history,
)


def status_payload(*, indicator="none", api_status="operational", incident=False):
    components = [
        {"id": "api", "name": "API", "status": api_status, "group": False, "group_id": None},
        {"id": "voice", "name": "Voice", "status": "operational", "group": True, "components": ["atl", "fra"]},
        {"id": "atl", "name": "Atlanta", "status": "operational", "group": False, "group_id": "voice"},
        {"id": "fra", "name": "Frankfurt", "status": "operational", "group": False, "group_id": "voice"},
    ]
    incidents = (
        [{
            "id": "incident-1",
            "name": "API errors",
            "status": "investigating",
            "impact": "major",
            "created_at": "2026-12-10T00:00:00Z",
            "updated_at": "2026-12-10T00:01:00Z",
            "incident_updates": [],
        }]
        if incident else []
    )
    return {
        "page": {
            "id": "page",
            "name": "Discord",
            "url": "https://discordstatus.com",
            "updated_at": "2026-12-10T00:00:00Z",
        },
        "status": {
            "indicator": indicator,
            "description": "All Systems Operational" if indicator == "none" else "Major System Outage",
        },
        "components": components,
        "incidents": incidents,
        "scheduled_maintenances": [],
    }


class FakePingWaiter:
    def wait(self, timeout=None):
        assert timeout == 3
        return True


class FakeGateway:
    def __init__(self):
        self.closed = False
        self.ping_calls = 0

    def recv(self, timeout=None):
        assert timeout == 10
        return json.dumps({"op": 10, "d": {"heartbeat_interval": 45000}})

    def ping(self):
        self.ping_calls += 1
        return FakePingWaiter()

    def close(self, code=1000, reason=""):
        self.closed = True


def fake_resolver(_host):
    return ["203.0.113.10", "2001:db8::10"], 0.25, None


AVIF_TEST_PAYLOAD = bytes.fromhex("000000186674797061766973000000006d73663161766973")


@pytest.fixture(autouse=True)
def fake_direct_tcp_probe(monkeypatch):
    def fake_probe(host, *, addresses=None, port=443, samples=3, timeout=1.5, **_kwargs):
        return {
            "status": "up",
            "transport": "direct_tcp_connect",
            "host": host,
            "port": port,
            "address": (addresses or ["203.0.113.10"])[0],
            "attempts": samples,
            "successes": samples,
            "packet_loss_pct": 0.0,
            "samples_ms": [20.0] * samples,
            "min_ms": 20.0,
            "avg_ms": 20.0,
            "median_ms": 20.0,
            "max_ms": 20.0,
            "jitter_ms": 0.0,
            "errors": [],
        }

    monkeypatch.setattr(telemetry, "probe_tcp_connect", fake_probe)


def make_http_client(*, outage=False, status=None):
    status = status or status_payload()

    def handler(request):
        if request.url.path == "/api/v10/gateway":
            return httpx.Response(200, json={"url": "wss://gateway.discord.gg/"}, request=request)
        if request.url.path == "/api/v2/summary.json":
            return httpx.Response(200, json=status, request=request)
        if request.url.path == "/api/v2/incidents.json":
            return httpx.Response(200, json={"page": status["page"], "incidents": []}, request=request)
        if request.url.path == "/api/v2/scheduled-maintenances.json":
            return httpx.Response(200, json={"page": status["page"], "scheduled_maintenances": []}, request=request)
        if outage and request.url.host == "discord.com" and request.url.path == "/":
            return httpx.Response(503, text="unavailable", request=request)
        if request.url.host == "cdn.discordapp.com" and request.url.path.endswith(".avif"):
            return httpx.Response(
                200,
                headers={"Content-Type": "image/avif"},
                content=AVIF_TEST_PAYLOAD,
                request=request,
            )
        return httpx.Response(200, text="ok", request=request)

    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)


def test_http_probe_emits_local_trace_and_safe_request_correlation_fields():
    def handler(request):
        return httpx.Response(
            200,
            headers={"X-Request-ID": "discord-request-1", "CF-Ray": "ray-abc"},
            text="ok",
            request=request,
        )

    http = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        probe, _payload = _probe_http(http, HTTP_TARGETS[0], fake_resolver)
    finally:
        http.close()

    assert len(probe["trace_id"]) == 32
    assert probe["request_attempts"] == 1
    assert len(probe["spans"]) == 1
    span = probe["spans"][0]
    assert span["trace_id"] == probe["trace_id"]
    assert span["method"] == "GET"
    assert span["route"] == "/"
    assert span["http_status"] == 200
    assert span["request_id"] == "discord-request-1"
    assert span["cf_ray"] == "ray-abc"
    assert span["duration_ms"] >= 0
    assert "authorization" not in str(span).casefold()


def test_retry_spans_share_trace_id_and_record_each_http_attempt():
    calls = 0

    class BrokenStream(httpx.SyncByteStream):
        def __init__(self, request):
            self.request = request

        def __iter__(self):
            yield b"partial"
            raise httpx.ReadError("simulated response read failure", request=self.request)

        def close(self):
            pass

    def handler(request):
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(200, stream=BrokenStream(request), request=request)
        return httpx.Response(200, text="ok", request=request)

    http = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        probe, _payload = _probe_http(http, HTTP_TARGETS[0], fake_resolver)
    finally:
        http.close()

    assert calls == 2
    assert probe["request_attempts"] == 2
    assert len(probe["spans"]) == 2
    assert probe["spans"][0]["trace_id"] == probe["trace_id"]
    assert probe["spans"][1]["trace_id"] == probe["trace_id"]
    assert probe["spans"][0]["span_id"] != probe["spans"][1]["span_id"]
    assert probe["spans"][0]["retryable"] is True
    assert probe["spans"][0]["retry_reason"] == "transient_response_read_failure"
    assert probe["spans"][1]["status"] == "ok"


def test_status_parser_preserves_official_voice_group_and_region_components():
    result = parse_status_summary(status_payload())

    assert result["page_name"] == "Discord"
    assert len(result["regions"]) == 2
    assert {item["name"] for item in result["regions"]} == {"Atlanta", "Frankfurt"}
    assert all(item["group_name"] == "Voice" for item in result["regions"])
    assert result["component_counts"]["total"] == 3


def test_trace_saves_live_baseline_and_gateway_hello_without_identifying(tmp_path):
    http = make_http_client()
    gateway = FakeGateway()
    observed = {}

    def websocket_connect(uri, **kwargs):
        observed["uri"] = uri
        observed["kwargs"] = kwargs
        return gateway

    result = collect_telemetry(
        str(tmp_path),
        http_client=http,
        websocket_connect=websocket_connect,
        resolver=fake_resolver,
    )

    assert result["initial_baseline"] is True
    assert result["overall"] == "operational"
    assert result["status_page"]["component_counts"]["regions"] == 2
    assert len(result["probes"]) == 11
    assert any(item["id"] == "discord-cdn-avif" for item in result["probes"])
    gateway_result = next(item for item in result["probes"] if item["id"] == "discord-gateway")
    assert gateway_result["status"] == "up"
    assert gateway_result["hello_received"] is True
    assert gateway_result["heartbeat_interval_ms"] == 45000
    assert gateway_result["connect_ms"] is not None
    assert gateway_result["hello_wait_ms"] is not None
    assert gateway_result["latency_ms"] == pytest.approx(
        gateway_result["connect_ms"] + gateway_result["hello_wait_ms"], abs=0.1
    )
    assert gateway_result["ping_rtt_ms"] is not None
    assert gateway_result["tcp_connect"]["transport"] == "direct_tcp_connect"
    assert gateway.ping_calls == 1
    assert "v=10" in observed["uri"]
    assert "encoding=json" in observed["uri"]
    assert observed["kwargs"]["compression"] is None
    assert gateway.closed is True

    state = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    assert state["schema_version"] == 4
    assert len(state["telemetry_history"]) == 1
    assert state["status_page_snapshot"]["indicator"] == "none"
    stored_web_probe = next(
        item for item in state["telemetry_history"][0]["probes"]
        if item["id"] == "discord-web"
    )
    assert stored_web_probe["trace_id"]
    assert stored_web_probe["spans"][0]["route"] == "/"


def test_trace_detects_live_probe_and_worldwide_status_changes(tmp_path):
    collect_telemetry(
        str(tmp_path),
        http_client=make_http_client(),
        websocket_connect=lambda *_args, **_kwargs: FakeGateway(),
        resolver=fake_resolver,
    )

    result = collect_telemetry(
        str(tmp_path),
        http_client=make_http_client(
            outage=True,
            status=status_payload(indicator="major", api_status="major_outage", incident=True),
        ),
        websocket_connect=lambda *_args, **_kwargs: FakeGateway(),
        resolver=fake_resolver,
    )

    event_types = {item["type"] for item in result["new_events"]}
    assert result["overall"] == "outage"
    assert "service_probe_change" in event_types
    assert "status_rollup_change" in event_types
    assert "status_component_change" in event_types
    assert "status_incident" in event_types


def test_gateway_url_rejects_non_discord_hosts():
    with pytest.raises(ValueError, match="official discord.gg"):
        _gateway_uri("wss://example.invalid/socket")


def test_gateway_url_preserves_existing_query_parameters():
    value = _gateway_uri("wss://gateway.discord.gg/?compress=zlib-stream")

    assert value.startswith("wss://gateway.discord.gg/")
    assert "compress=zlib-stream" in value
    assert "v=10" in value
    assert "encoding=json" in value


def test_telemetry_history_reports_availability_and_latency_percentiles():
    now = datetime.now(timezone.utc)
    history = [
        {
            "timestamp": (now - timedelta(minutes=2)).isoformat(),
            "probes": [{"id": "api", "status": "up", "latency_ms": 10.0}],
        },
        {
            "timestamp": (now - timedelta(minutes=1)).isoformat(),
            "probes": [{"id": "api", "status": "up", "latency_ms": 30.0}],
        },
        {
            "timestamp": now.isoformat(),
            "probes": [{"id": "api", "status": "down", "latency_ms": 100.0}],
        },
    ]

    result = summarize_history(history, hours=24)["api"]

    assert result["samples"] == 3
    assert result["up_samples"] == 2
    assert result["availability_pct"] == pytest.approx(66.67)
    assert result["latency_ms_p50"] == 10.0
    assert result["latency_ms_p95"] == 30.0


def test_api_probe_does_not_send_a_discord_token(tmp_path):
    auth_headers = []

    def handler(request):
        auth_headers.append(request.headers.get("authorization"))
        if request.url.path == "/api/v10/gateway":
            return httpx.Response(200, json={"url": "wss://gateway.discord.gg/"}, request=request)
        if request.url.path == "/api/v2/summary.json":
            return httpx.Response(200, json=status_payload(), request=request)
        if request.url.path == "/api/v2/incidents.json":
            return httpx.Response(200, json={"page": status_payload()["page"], "incidents": []}, request=request)
        if request.url.path == "/api/v2/scheduled-maintenances.json":
            return httpx.Response(200, json={"page": status_payload()["page"], "scheduled_maintenances": []}, request=request)
        if request.url.host == "cdn.discordapp.com" and request.url.path.endswith(".avif"):
            return httpx.Response(
                200,
                headers={"Content-Type": "image/avif"},
                content=AVIF_TEST_PAYLOAD,
                request=request,
            )
        return httpx.Response(200, text="ok", request=request)

    http = httpx.Client(transport=httpx.MockTransport(handler))
    collect_telemetry(
        str(tmp_path),
        http_client=http,
        websocket_connect=lambda *_args, **_kwargs: FakeGateway(),
        resolver=fake_resolver,
    )

    assert auth_headers
    assert all(value is None for value in auth_headers)



def test_official_voice_region_outage_affects_overall_health():
    status = parse_status_summary(status_payload())
    status["regions"][0]["status"] = "partial_outage"
    status["components"][1]["status"] = "partial_outage"

    assert _overall_status([], status) == "degraded"


def test_gateway_url_rejects_nonstandard_ports_and_credentials():
    with pytest.raises(ValueError):
        _gateway_uri("wss://gateway.discord.gg:444/")
    with pytest.raises(ValueError):
        _gateway_uri("wss://user@gateway.discord.gg/")


def test_trace_records_incident_and_component_removal_transitions(tmp_path):
    initial_status = status_payload(incident=True)
    initial_status["components"].append({
        "id": "retired-region",
        "name": "Retired Region",
        "status": "operational",
        "group": False,
        "group_id": None,
    })
    collect_telemetry(
        str(tmp_path),
        http_client=make_http_client(status=initial_status),
        websocket_connect=lambda *_args, **_kwargs: FakeGateway(),
        resolver=fake_resolver,
    )

    result = collect_telemetry(
        str(tmp_path),
        http_client=make_http_client(status=status_payload()),
        websocket_connect=lambda *_args, **_kwargs: FakeGateway(),
        resolver=fake_resolver,
    )

    transitions = [
        item for item in result["new_events"]
        if item["type"] in ("status_incident", "status_component_removed")
    ]
    assert any("no longer listed" in item["title"] for item in transitions)
    assert any(item["type"] == "status_component_removed" for item in transitions)


def test_unknown_official_status_is_not_reported_as_operational():
    status = parse_status_summary(status_payload())
    status["status"]["indicator"] = "unknown"

    assert _overall_status([], status) == "unknown"


def test_gateway_url_is_cached_between_live_samples(tmp_path):
    gateway_calls = 0

    def handler(request):
        nonlocal gateway_calls
        if request.url.path == "/api/v10/gateway":
            gateway_calls += 1
            return httpx.Response(200, json={"url": "wss://gateway.discord.gg/"}, request=request)
        if request.url.path == "/api/v2/summary.json":
            return httpx.Response(200, json=status_payload(), request=request)
        if request.url.host == "cdn.discordapp.com" and request.url.path.endswith(".avif"):
            return httpx.Response(
                200,
                headers={"Content-Type": "image/avif"},
                content=AVIF_TEST_PAYLOAD,
                request=request,
            )
        return httpx.Response(200, text="ok", request=request)

    http = httpx.Client(transport=httpx.MockTransport(handler))
    first = collect_telemetry(
        str(tmp_path),
        http_client=http,
        websocket_connect=lambda *_args, **_kwargs: FakeGateway(),
        resolver=fake_resolver,
    )
    second = collect_telemetry(
        str(tmp_path),
        http_client=http,
        websocket_connect=lambda *_args, **_kwargs: FakeGateway(),
        resolver=fake_resolver,
    )

    api_probe = next(item for item in second["probes"] if item["id"] == "discord-api")
    assert gateway_calls == 1
    assert api_probe["status"] == "cached"
    assert api_probe["cached"] is True
    assert second["overall"] == "operational"
    assert first["probes"]
    assert second["new_events"] == []


def test_failed_cached_gateway_connection_refreshes_url_once(tmp_path):
    gateway_calls = 0
    websocket_calls = 0

    def handler(request):
        nonlocal gateway_calls
        if request.url.path == "/api/v10/gateway":
            gateway_calls += 1
            path = "/gateway-v2/" if gateway_calls > 1 else "/"
            return httpx.Response(
                200,
                json={"url": f"wss://gateway.discord.gg{path}"},
                request=request,
            )
        if request.url.path == "/api/v2/summary.json":
            return httpx.Response(200, json=status_payload(), request=request)
        if request.url.host == "cdn.discordapp.com" and request.url.path.endswith(".avif"):
            return httpx.Response(
                200,
                headers={"Content-Type": "image/avif"},
                content=AVIF_TEST_PAYLOAD,
                request=request,
            )
        return httpx.Response(200, text="ok", request=request)

    def connect(uri, **_kwargs):
        nonlocal websocket_calls
        websocket_calls += 1
        if websocket_calls == 1:
            raise OSError("cached Gateway URL connection failed")
        return FakeGateway()

    http = httpx.Client(transport=httpx.MockTransport(handler))
    collect_telemetry(
        str(tmp_path),
        http_client=http,
        websocket_connect=lambda *_args, **_kwargs: FakeGateway(),
        resolver=fake_resolver,
    )
    result = collect_telemetry(
        str(tmp_path),
        http_client=http,
        websocket_connect=connect,
        resolver=fake_resolver,
    )

    api_probe = next(item for item in result["probes"] if item["id"] == "discord-api")
    gateway_probe = next(item for item in result["probes"] if item["id"] == "discord-gateway")
    state = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))

    assert gateway_calls == 2
    assert websocket_calls == 2  # failed cached URL, then successful refreshed URL
    assert api_probe["status"] == "up"
    assert gateway_probe["status"] == "up"
    assert state["gateway_url"] == "wss://gateway.discord.gg/gateway-v2/"
    assert state["gateway_url_fetched_at"] == result["timestamp"]



def test_http_probe_separates_tcp_connect_ttfb_and_body_download(monkeypatch):
    import discord_api_trace.telemetry as telemetry_module

    target = HttpTarget(
        "discord-web",
        "Discord Web",
        "web",
        "https://discord.com/",
    )
    monkeypatch.setattr(
        telemetry_module,
        "probe_tcp_connect",
        lambda host, **_kwargs: {
            "status": "up",
            "transport": "direct_tcp_connect",
            "host": host,
            "avg_ms": 18.5,
            "samples_ms": [18.0, 18.5, 19.0],
            "packet_loss_pct": 0.0,
        },
    )
    client = httpx.Client(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, content=b"payload", request=request)
        )
    )

    probe, _payload = _probe_http(client, target, fake_resolver)

    assert probe["tcp_connect"]["avg_ms"] == 18.5
    assert probe["tcp_connect"]["transport"] == "direct_tcp_connect"
    assert probe["ttfb_ms"] is not None
    assert probe["download_ms"] is not None
    assert probe["latency_ms"] >= probe["ttfb_ms"]


def test_summarize_history_keeps_http_tcp_and_gateway_rtt_separate():
    history = [
        {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "probes": [
                {
                    "id": "discord-web",
                    "status": "up",
                    "latency_ms": 80.0,
                    "tcp_connect": {"avg_ms": 20.0, "packet_loss_pct": 0.0},
                },
                {
                    "id": "discord-gateway",
                    "status": "up",
                    "latency_ms": 60.0,
                    "ping_rtt_ms": 25.0,
                    "tcp_connect": {"avg_ms": 15.0, "packet_loss_pct": 0.0},
                },
            ],
        }
    ]

    metrics = summarize_history(history)

    assert metrics["discord-web"]["tcp_connect_ms_p50"] == 20.0
    assert metrics["discord-gateway"]["tcp_connect_ms_p50"] == 15.0
    assert metrics["discord-gateway"]["ping_rtt_ms_p50"] == 25.0
    assert metrics["discord-gateway"]["latency_ms_p50"] == 60.0


def test_http_probe_enforces_a_strict_response_body_limit():
    target = HttpTarget(
        "large-page",
        "Large response",
        "test",
        "https://discord.com/",
        max_body_bytes=64,
    )
    client = httpx.Client(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, content=b"x" * 10_000, request=request)
        )
    )

    probe, payload = _probe_http(client, target, fake_resolver)

    assert probe["status"] == "up"
    assert probe["body_truncated"] is True
    assert probe["bytes_received"] == 65
    assert payload is None


def test_http_probe_classifies_rate_limit_and_exposes_retry_after():
    target = HttpTarget(
        "discord-api",
        "Discord API",
        "api",
        "https://discord.com/api/v10/gateway",
    )
    client = httpx.Client(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                429,
                headers={"Retry-After": "17", "X-RateLimit-Remaining": "0"},
                json={"message": "rate limited", "retry_after": 17},
                request=request,
            )
        )
    )

    probe, _payload = _probe_http(client, target, fake_resolver)

    assert probe["status"] == "degraded"
    assert probe["http_classification"] == "rate_limited"
    assert probe["retry_after_seconds"] == 17.0
    assert probe["rate_limit_remaining"] == "0"


def test_status_history_endpoints_capture_resolved_incidents_and_completed_maintenance(tmp_path):
    incident = {
        "id": "incident-resolved",
        "name": "Previous API degradation",
        "status": "resolved",
        "impact": "minor",
        "created_at": "2026-12-09T12:00:00Z",
        "updated_at": "2026-12-09T12:40:00Z",
        "resolved_at": "2026-12-09T12:40:00Z",
        "shortlink": "https://discordstatus.com/incidents/incident-resolved",
        "incident_updates": [
            {
                "id": "update-1",
                "status": "resolved",
                "body": "The issue is resolved.",
                "created_at": "2026-12-09T12:40:00Z",
            }
        ],
    }
    maintenance = {
        "id": "maintenance-complete",
        "name": "Voice infrastructure maintenance",
        "status": "completed",
        "impact": "none",
        "created_at": "2026-12-08T12:00:00Z",
        "updated_at": "2026-12-08T13:00:00Z",
        "scheduled_for": "2026-12-08T12:00:00Z",
        "scheduled_until": "2026-12-08T13:00:00Z",
        "resolved_at": "2026-12-08T13:00:00Z",
        "shortlink": "https://discordstatus.com/incidents/maintenance-complete",
        "incident_updates": [],
    }

    def handler(request):
        if request.url.path == "/api/v10/gateway":
            return httpx.Response(200, json={"url": "wss://gateway.discord.gg/"}, request=request)
        if request.url.path == "/api/v2/summary.json":
            return httpx.Response(200, json=status_payload(), request=request)
        if request.url.path == "/api/v2/incidents.json":
            return httpx.Response(200, json={"page": status_payload()["page"], "incidents": [incident]}, request=request)
        if request.url.path == "/api/v2/scheduled-maintenances.json":
            return httpx.Response(200, json={"page": status_payload()["page"], "scheduled_maintenances": [maintenance]}, request=request)
        if request.url.host == "cdn.discordapp.com" and request.url.path.endswith(".avif"):
            return httpx.Response(
                200,
                headers={"Content-Type": "image/avif"},
                content=AVIF_TEST_PAYLOAD,
                request=request,
            )
        return httpx.Response(200, text="ok", request=request)

    result = collect_telemetry(
        str(tmp_path),
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        websocket_connect=lambda *_args, **_kwargs: FakeGateway(),
        resolver=fake_resolver,
    )

    assert result["status_history"]["incidents"][0]["status"] == "resolved"
    assert result["status_history"]["maintenances"][0]["status"] == "completed"
    assert result["status_history"]["incidents"][0]["recent_updates"][0]["body"] == "The issue is resolved."
    assert result["status_history"]["last_fetched_at"] == result["timestamp"]


def test_status_history_is_throttled_between_deep_refreshes(tmp_path):
    calls = {"incidents": 0, "maintenances": 0}

    def handler(request):
        if request.url.path == "/api/v10/gateway":
            return httpx.Response(200, json={"url": "wss://gateway.discord.gg/"}, request=request)
        if request.url.path == "/api/v2/summary.json":
            return httpx.Response(200, json=status_payload(), request=request)
        if request.url.path == "/api/v2/incidents.json":
            calls["incidents"] += 1
            return httpx.Response(200, json={"page": status_payload()["page"], "incidents": []}, request=request)
        if request.url.path == "/api/v2/scheduled-maintenances.json":
            calls["maintenances"] += 1
            return httpx.Response(200, json={"page": status_payload()["page"], "scheduled_maintenances": []}, request=request)
        if request.url.host == "cdn.discordapp.com" and request.url.path.endswith(".avif"):
            return httpx.Response(
                200,
                headers={"Content-Type": "image/avif"},
                content=AVIF_TEST_PAYLOAD,
                request=request,
            )
        return httpx.Response(200, text="ok", request=request)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    collect_telemetry(
        str(tmp_path),
        http_client=client,
        websocket_connect=lambda *_args, **_kwargs: FakeGateway(),
        resolver=fake_resolver,
    )
    second = collect_telemetry(
        str(tmp_path),
        http_client=client,
        websocket_connect=lambda *_args, **_kwargs: FakeGateway(),
        resolver=fake_resolver,
    )

    assert calls == {"incidents": 1, "maintenances": 1}
    assert second["status_history"]["cached"] is True



def test_history_feed_failure_does_not_change_live_service_rollup(tmp_path):
    def handler(request):
        if request.url.path == "/api/v10/gateway":
            return httpx.Response(200, json={"url": "wss://gateway.discord.gg/"}, request=request)
        if request.url.path == "/api/v2/summary.json":
            return httpx.Response(200, json=status_payload(), request=request)
        if request.url.path in ("/api/v2/incidents.json", "/api/v2/scheduled-maintenances.json"):
            return httpx.Response(503, text="history temporarily unavailable", request=request)
        if request.url.host == "cdn.discordapp.com" and request.url.path.endswith(".avif"):
            return httpx.Response(
                200,
                headers={"Content-Type": "image/avif"},
                content=AVIF_TEST_PAYLOAD,
                request=request,
            )
        return httpx.Response(200, text="ok", request=request)

    result = collect_telemetry(
        str(tmp_path),
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        websocket_connect=lambda *_args, **_kwargs: FakeGateway(),
        resolver=fake_resolver,
    )

    assert result["overall"] == "operational"
    assert result["status_history"]["error"] is not None
    assert any(item["category"] == "status-history" for item in result["errors"])


def test_status_history_failure_uses_retry_backoff():
    now = datetime.now(timezone.utc)
    state = {
        "status_history_last_fetched_at": (now - timedelta(minutes=10)).isoformat(),
        "status_history_last_attempt_at": (now - timedelta(seconds=30)).isoformat(),
    }

    assert _status_history_due(state, now) is False
    state["status_history_last_attempt_at"] = (now - timedelta(seconds=61)).isoformat()
    assert _status_history_due(state, now) is True


def test_resolved_incident_is_logged_once_with_final_state(tmp_path):
    incident_active = {
        "id": "incident-1",
        "name": "Voice connection degradation",
        "status": "monitoring",
        "impact": "minor",
        "created_at": "2026-12-10T00:00:00Z",
        "updated_at": "2026-12-10T00:10:00Z",
        "incident_updates": [],
    }
    incident_resolved = {
        **incident_active,
        "status": "resolved",
        "updated_at": "2026-12-10T00:30:00Z",
        "resolved_at": "2026-12-10T00:30:00Z",
    }
    summary_first = status_payload(incident=True)
    summary_first["incidents"][0]["id"] = "incident-1"
    summary_first["incidents"][0]["status"] = "monitoring"
    summary_second = status_payload()

    def build_client(summary, history_incident):
        def handler(request):
            if request.url.path == "/api/v10/gateway":
                return httpx.Response(200, json={"url": "wss://gateway.discord.gg/"}, request=request)
            if request.url.path == "/api/v2/summary.json":
                return httpx.Response(200, json=summary, request=request)
            if request.url.path == "/api/v2/incidents.json":
                return httpx.Response(200, json={"page": summary["page"], "incidents": [history_incident]}, request=request)
            if request.url.path == "/api/v2/scheduled-maintenances.json":
                return httpx.Response(200, json={"page": summary["page"], "scheduled_maintenances": []}, request=request)
            if request.url.host == "cdn.discordapp.com" and request.url.path.endswith(".avif"):
                return httpx.Response(
                    200,
                    headers={"Content-Type": "image/avif"},
                    content=AVIF_TEST_PAYLOAD,
                    request=request,
                )
            return httpx.Response(200, text="ok", request=request)
        return httpx.Client(transport=httpx.MockTransport(handler))

    collect_telemetry(
        str(tmp_path),
        http_client=build_client(summary_first, incident_active),
        websocket_connect=lambda *_args, **_kwargs: FakeGateway(),
        resolver=fake_resolver,
    )
    path = tmp_path / "state.json"
    saved = json.loads(path.read_text(encoding="utf-8"))
    saved["status_history_last_fetched_at"] = "2026-12-10T00:00:00+00:00"
    saved["status_history_last_attempt_at"] = "2026-12-10T00:00:00+00:00"
    path.write_text(json.dumps(saved), encoding="utf-8")

    result = collect_telemetry(
        str(tmp_path),
        http_client=build_client(summary_second, incident_resolved),
        websocket_connect=lambda *_args, **_kwargs: FakeGateway(),
        resolver=fake_resolver,
    )

    incident_events = [
        item for item in result["new_events"]
        if item.get("event_id") == "incident-1" or "incident-1" in item.get("id", "")
    ]
    assert len(incident_events) == 1
    assert incident_events[0]["type"] == "status_incident_history"
    assert incident_events[0]["record"]["status"] == "resolved"
    assert "no longer listed" not in incident_events[0]["title"]


def test_gateway_ping_failure_does_not_erase_a_successful_hello():
    class PingTimeoutGateway(FakeGateway):
        def ping(self):
            class TimedOut:
                def wait(self, timeout=None):
                    return False
            return TimedOut()

    result = __import__("discord_api_trace.telemetry", fromlist=["_probe_gateway"])._probe_gateway(
        "wss://gateway.discord.gg/",
        fake_resolver,
        lambda *_args, **_kwargs: PingTimeoutGateway(),
    )

    assert result["status"] == "up"
    assert result["hello_received"] is True
    assert result["ping_rtt_ms"] is None
    assert result["ping_error"] == "Gateway Ping/Pong did not complete within 3 seconds"


def test_summarize_history_keeps_tcp_success_when_http_probe_is_down():
    history = [
        {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "probes": [
                {
                    "id": "discord-web",
                    "status": "down",
                    "latency_ms": 250.0,
                    "tcp_connect": {
                        "status": "up",
                        "avg_ms": 18.0,
                        "packet_loss_pct": 0.0,
                    },
                }
            ],
        }
    ]

    metrics = summarize_history(history)

    assert metrics["discord-web"]["availability_pct"] == 0.0
    assert metrics["discord-web"]["tcp_connect_ms_p50"] == 18.0



def test_http_probe_uses_retry_after_json_fallback_and_records_bucket_metadata():
    target = HttpTarget(
        "discord-api",
        "Discord API",
        "api",
        "https://discord.com/api/v10/gateway",
    )
    client = httpx.Client(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                429,
                headers={
                    "X-RateLimit-Limit": "10",
                    "X-RateLimit-Remaining": "0",
                    "X-RateLimit-Reset": "1796900000.125",
                    "X-RateLimit-Reset-After": "64.57",
                    "X-RateLimit-Bucket": "discord-api-bucket",
                    "X-RateLimit-Scope": "global",
                    "X-RateLimit-Global": "true",
                },
                json={"message": "rate limited", "retry_after": 4.25, "global": True},
                request=request,
            )
        )
    )

    probe, _payload = _probe_http(client, target, fake_resolver)

    assert probe["status"] == "degraded"
    assert probe["http_classification"] == "rate_limited"
    assert probe["retry_after_seconds"] == pytest.approx(4.25)
    assert probe["rate_limit"] == {
        "limit": "10",
        "remaining": "0",
        "reset_epoch": pytest.approx(1796900000.125),
        "reset_after_seconds": pytest.approx(64.57),
        "bucket": "discord-api-bucket",
        "scope": "global",
        "global": True,
    }


def test_http_probe_prefers_retry_after_header_over_json_body():
    target = HttpTarget(
        "discord-api",
        "Discord API",
        "api",
        "https://discord.com/api/v10/gateway",
    )
    client = httpx.Client(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                429,
                headers={"Retry-After": "17"},
                json={"message": "rate limited", "retry_after": 4.25, "global": False},
                request=request,
            )
        )
    )

    probe, _payload = _probe_http(client, target, fake_resolver)

    assert probe["retry_after_seconds"] == 17.0




def test_status_history_retries_transient_tls_handshake_timeouts(monkeypatch):
    target = HttpTarget(
        "discord-status-incidents",
        "Discord Recent Incident History",
        "status-history",
        "https://discordstatus.com/api/v2/incidents.json",
        parse_json=True,
        connect_retries=2,
    )
    attempts = 0

    def handler(request):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise httpx.ConnectTimeout("TLS handshake operation timed out", request=request)
        return httpx.Response(
            200,
            json={"page": status_payload()["page"], "incidents": []},
            request=request,
        )

    monkeypatch.setattr(telemetry.time, "sleep", lambda _seconds: None)
    client = httpx.Client(transport=httpx.MockTransport(handler))

    probe, payload = _probe_http(client, target, fake_resolver)

    assert attempts == 2
    assert probe["status"] == "up"
    assert probe["http_status"] == 200
    assert payload == {"page": status_payload()["page"], "incidents": []}


def test_proxy_tls_handshake_error_explains_http_connect_scheme_without_secrets(monkeypatch):
    target = HttpTarget(
        "discord-status-incidents",
        "Discord Recent Incident History",
        "status-history",
        "https://discordstatus.com/api/v2/incidents.json",
        parse_json=True,
    )
    monkeypatch.setattr(
        telemetry,
        "getproxies",
        lambda: {"https": "https://private-user:private-password@proxy.example:443"},
    )

    def handler(request):
        raise httpx.ProxyError("TLS handshake operation timed out", request=request)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    probe, payload = _probe_http(client, target, fake_resolver)

    assert probe["status"] == "down"
    assert probe["error_type"] == "ProxyError"
    assert "HTTPS_PROXY" in probe["error"]
    assert "http://" in probe["error"]
    assert "private-user" not in probe["error"]
    assert "private-password" not in probe["error"]
    assert payload is None

def test_discord_cdn_avif_probe_validates_documented_image_output():
    target = next(item for item in telemetry.HTTP_TARGETS if item.id == "discord-cdn-avif")
    client = httpx.Client(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200,
                headers={"Content-Type": "image/avif"},
                content=AVIF_TEST_PAYLOAD,
                request=request,
            )
        )
    )

    probe, _payload = _probe_http(client, target, fake_resolver)

    assert target.url == "https://cdn.discordapp.com/icons/613425648685547541/a_bfb2cf26ad02a48775b9f73abf1fd6f6.avif?size=64&animated=true"
    assert target.expected_image_format == "avif"
    assert probe["status"] == "up"
    assert probe["content_type"] == "image/avif"
    assert probe["tcp_connect"]["status"] == "skipped"


def test_discord_cdn_avif_probe_degrades_on_unexpected_content_type():
    target = next(item for item in telemetry.HTTP_TARGETS if item.id == "discord-cdn-avif")
    client = httpx.Client(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200,
                headers={"Content-Type": "text/html"},
                content=b"unexpected proxy page",
                request=request,
            )
        )
    )

    probe, _payload = _probe_http(client, target, fake_resolver)

    assert probe["status"] == "degraded"
    assert probe["http_classification"] == "unexpected_content_type"
    assert "image/avif" in probe["error"]

def test_discord_cdn_avif_probe_rejects_non_avif_payload_even_with_matching_mime_type():
    target = next(item for item in telemetry.HTTP_TARGETS if item.id == "discord-cdn-avif")
    client = httpx.Client(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200,
                headers={"Content-Type": "image/avif"},
                content=b"not an AVIF file",
                request=request,
            )
        )
    )

    probe, _payload = _probe_http(client, target, fake_resolver)

    assert probe["status"] == "degraded"
    assert probe["http_classification"] == "unexpected_image_format"
    assert "AVIF" in probe["error"]
def test_history_http_targets_have_recovery_timeouts_and_bounded_retries():
    targets = {
        item.id: item for item in telemetry.HTTP_TARGETS
        if item.category == "status-history"
    }

    assert set(targets) == {"discord-status-incidents", "discord-status-maintenances"}
    for target in targets.values():
        assert target.connect_timeout == 12.0
        assert target.read_timeout == 8.0
        assert target.connect_retries == 2
        assert target.read_retries == 1



def test_status_history_refresh_keeps_successful_feed_when_other_feed_fails(tmp_path):
    incident = {
        "id": "incident-history-ok",
        "name": "Resolved API incident",
        "status": "resolved",
        "impact": "minor",
        "created_at": "2026-12-10T12:00:00Z",
        "updated_at": "2026-12-10T13:00:00Z",
        "incident_updates": [],
    }

    def handler(request):
        if request.url.path == "/api/v10/gateway":
            return httpx.Response(200, json={"url": "wss://gateway.discord.gg/"}, request=request)
        if request.url.path == "/api/v2/summary.json":
            return httpx.Response(200, json=status_payload(), request=request)
        if request.url.path == "/api/v2/incidents.json":
            return httpx.Response(200, json={"page": status_payload()["page"], "incidents": [incident]}, request=request)
        if request.url.path == "/api/v2/scheduled-maintenances.json":
            return httpx.Response(503, text="maintenance feed unavailable", request=request)
        if request.url.host == "cdn.discordapp.com" and request.url.path.endswith(".avif"):
            return httpx.Response(200, headers={"Content-Type": "image/avif"}, content=AVIF_TEST_PAYLOAD, request=request)
        return httpx.Response(200, text="ok", request=request)

    result = collect_telemetry(
        str(tmp_path),
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        websocket_connect=lambda *_args, **_kwargs: FakeGateway(),
        resolver=fake_resolver,
    )

    assert result["status_history"]["incidents"][0]["id"] == "incident-history-ok"
    assert result["status_history"]["maintenances"] == []
    assert result["status_history"]["last_fetched_at"] is None
    assert "maintenance" in result["status_history"]["error"].casefold()
    state = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    assert state["status_incident_history"][0]["id"] == "incident-history-ok"


def test_status_history_read_timeout_is_retried_without_reusing_partial_body(monkeypatch):
    target = next(item for item in telemetry.HTTP_TARGETS if item.id == "discord-status-maintenances")
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ReadTimeout("idle read timeout", request=request)
        return httpx.Response(
            200,
            json={"page": {"id": "discord"}, "scheduled_maintenances": []},
            request=request,
        )

    monkeypatch.setattr(telemetry.time, "sleep", lambda _seconds: None)
    client = httpx.Client(transport=httpx.MockTransport(handler))
    probe, payload = _probe_http(client, target, fake_resolver)

    assert calls == 2
    assert probe["status"] == "up"
    assert probe["request_attempts"] == 2
    assert payload["scheduled_maintenances"] == []


def test_discord_get_gateway_request_uses_documented_bot_user_agent():
    target = next(item for item in telemetry.HTTP_TARGETS if item.id == "discord-api")
    observed = {}

    def handler(request):
        observed["user_agent"] = request.headers.get("user-agent")
        return httpx.Response(200, json={"url": "wss://gateway.discord.gg/"}, request=request)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    probe, payload = _probe_http(client, target, fake_resolver)

    assert probe["status"] == "up"
    assert payload == {"url": "wss://gateway.discord.gg/"}
    assert observed["user_agent"].startswith(
        "DiscordBot (https://github.com/flashhez777/discord-api-trace, "
    )
def test_raw_openssl_handshake_timeout_has_actionable_diagnostic(monkeypatch):
    monkeypatch.setattr(telemetry, "getproxies", lambda: {})

    message = telemetry._transport_error_message(
        TimeoutError("_ssl.c:1130: The handshake operation timed out")
    )

    assert "TLS handshake timed out" in message
    assert "certificate verification enabled" in message


def test_raw_openssl_handshake_timeout_mentions_https_proxy_scheme_when_configured(monkeypatch):
    monkeypatch.setattr(
        telemetry,
        "getproxies",
        lambda: {"https": "https://user:secret@proxy.example:443"},
    )

    message = telemetry._transport_error_message(
        TimeoutError("_ssl.c:1130: The handshake operation timed out")
    )

    assert "HTTPS_PROXY" in message
    assert "http://" in message
    assert "user" not in message
    assert "secret" not in message
    assert "proxy.example" not in message


def test_create_http_client_uses_explicit_verified_system_ca_context(monkeypatch):
    sentinel_context = object()
    captured = {}

    def fake_client(**kwargs):
        captured.update(kwargs)
        return "client"

    monkeypatch.setattr(telemetry, "_create_verified_ssl_context", lambda: sentinel_context)
    monkeypatch.setattr(telemetry.httpx, "Client", fake_client)

    client = telemetry.create_http_client()

    assert client == "client"
    assert captured["verify"] is sentinel_context
    assert captured["trust_env"] is True


def test_verified_ssl_context_keeps_hostname_and_certificate_validation_enabled(monkeypatch):
    import ssl

    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.delenv("SSL_CERT_DIR", raising=False)
    monkeypatch.delenv("DISCORD_API_TRACE_CA_FILE", raising=False)

    context = telemetry._create_verified_ssl_context()

    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True


def test_verified_ssl_context_loads_explicit_extra_ca_bundle(monkeypatch):
    import certifi

    monkeypatch.setenv("SSL_CERT_FILE", certifi.where())
    monkeypatch.delenv("SSL_CERT_DIR", raising=False)
    monkeypatch.delenv("DISCORD_API_TRACE_CA_FILE", raising=False)

    context = telemetry._create_verified_ssl_context()

    assert context.verify_mode == __import__("ssl").CERT_REQUIRED
    assert context.check_hostname is True


def test_resolve_host_retries_transient_system_dns_failures(monkeypatch):
    calls = []

    def flaky_getaddrinfo(host, port, family, type):
        calls.append((host, port, family, type))
        if len(calls) < 3:
            raise OSError(11001, "getaddrinfo failed")
        return [
            (telemetry.socket.AF_INET, telemetry.socket.SOCK_STREAM, 6, "", ("203.0.113.10", port)),
        ]

    monkeypatch.setattr(telemetry.socket, "getaddrinfo", flaky_getaddrinfo)
    monkeypatch.setattr(telemetry.time, "sleep", lambda _seconds: None)

    addresses, _latency_ms, error = telemetry.resolve_host("discord.com")

    assert len(calls) == 3
    assert addresses == ["203.0.113.10"]
    assert error is None


def test_dns_resolution_error_has_actionable_diagnostic():
    request = httpx.Request("GET", "https://discord.com/")
    error = httpx.ConnectError("[Errno 11001] getaddrinfo failed", request=request)

    message = telemetry._transport_error_message(error)

    assert "DNS name resolution failed" in message
    assert "configured DNS server" in message
    assert "VPN" in message




def test_http_connection_retry_does_not_repeat_certificate_verification_failure():
    target = HttpTarget(
        "discord-api",
        "Discord REST API",
        "api",
        "https://discord.com/api/v10/gateway",
        connect_retries=2,
    )
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        error = httpx.ConnectError("TLS connection setup failed", request=request)
        error.__cause__ = __import__("ssl").SSLCertVerificationError(
            1,
            "[SSL: CERTIFICATE_VERIFY_FAILED] self-signed certificate in certificate chain",
        )
        raise error

    client = httpx.Client(transport=httpx.MockTransport(handler))

    with pytest.raises(httpx.ConnectError):
        with telemetry._stream_with_connect_retries(client, target, {}):
            pytest.fail("A failed TLS verification must not produce an HTTP response")

    assert calls == 1


def test_dns_diagnostic_follows_wrapped_getaddrinfo_error():
    request = httpx.Request("GET", "https://discord.com/")
    root = OSError(11001, "getaddrinfo failed")
    error = httpx.ConnectError("connection setup failed", request=request)
    error.__cause__ = root

    message = telemetry._transport_error_message(error)

    assert "DNS name resolution failed" in message
    assert "Windows" in message
    assert "11001" in message


def test_resolve_host_uses_unspecified_family_and_retries_windows_11001(monkeypatch):
    calls = []
    waits = []

    def flaky_getaddrinfo(host, port, family, type):
        calls.append((host, port, family, type))
        if len(calls) < 5:
            raise OSError(11001, "getaddrinfo failed")
        return [
            (telemetry.socket.AF_INET, telemetry.socket.SOCK_STREAM, 6, "", ("203.0.113.10", port)),
        ]

    monkeypatch.setattr(telemetry.socket, "getaddrinfo", flaky_getaddrinfo)
    monkeypatch.setattr(telemetry.time, "sleep", waits.append)

    addresses, _latency_ms, error = telemetry.resolve_host("discord.com")

    assert len(calls) == 5
    assert all(call[2] == telemetry.socket.AF_UNSPEC for call in calls)
    assert addresses == ["203.0.113.10"]
    assert error is None
    assert len(waits) == 4


def test_gateway_connection_retries_transient_windows_dns_error(monkeypatch):
    calls = 0
    monkeypatch.setattr(telemetry.time, "sleep", lambda _seconds: None)

    def flaky_connect(_uri, **_kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OSError(11001, "getaddrinfo failed")
        return FakeGateway()

    result = telemetry._probe_gateway(
        "wss://gateway.discord.gg/",
        fake_resolver,
        flaky_connect,
    )

    assert calls == 2
    assert result["status"] == "up"
    assert result["hello_received"] is True
    assert result["connect_attempts"] == 2


def test_verified_ssl_context_loads_application_specific_ca_bundle(monkeypatch, tmp_path):
    import truststore

    ca_file = tmp_path / "organization-root.pem"
    ca_file.write_text("test CA bundle placeholder", encoding="ascii")
    captured = {}
    original_context = truststore.SSLContext

    class RecordingContext:
        def __init__(self, protocol):
            self.protocol = protocol
            self.verify_mode = None
            self.check_hostname = None

        def load_verify_locations(self, *, cafile=None, capath=None):
            captured.setdefault("locations", []).append((cafile, capath))

    monkeypatch.setattr(truststore, "SSLContext", RecordingContext)
    monkeypatch.setenv("DISCORD_API_TRACE_CA_FILE", str(ca_file))
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.delenv("SSL_CERT_DIR", raising=False)

    context = telemetry._create_verified_ssl_context()

    assert context.verify_mode == __import__("ssl").CERT_REQUIRED
    assert context.check_hostname is True
    assert captured["locations"] == [(str(ca_file), None)]
    monkeypatch.setattr(truststore, "SSLContext", original_context)


def test_verified_ssl_context_rejects_missing_custom_ca_file(monkeypatch, tmp_path):
    monkeypatch.setenv("DISCORD_API_TRACE_CA_FILE", str(tmp_path / "missing-root.pem"))
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.delenv("SSL_CERT_DIR", raising=False)

    with pytest.raises(ValueError, match="DISCORD_API_TRACE_CA_FILE"):
        telemetry._create_verified_ssl_context()


def test_tls_trust_summary_reports_ca_configuration_without_exposing_paths(monkeypatch, tmp_path):
    ca_file = tmp_path / "private-network-root.pem"
    ca_file.write_text("placeholder", encoding="ascii")
    monkeypatch.setenv("DISCORD_API_TRACE_CA_FILE", str(ca_file))
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.delenv("SSL_CERT_DIR", raising=False)

    result = telemetry.tls_trust_configuration_summary()

    assert result["verification"] == "required"
    assert result["system_trust_store"] is True
    assert result["additional_ca_sources"]["DISCORD_API_TRACE_CA_FILE"] == {
        "configured": True,
        "available": True,
    }
    assert str(tmp_path) not in repr(result)

def test_self_signed_certificate_error_explains_system_ca_trust_without_disabling_tls():
    request = httpx.Request("GET", "https://discord.com/")
    error = httpx.ConnectError(
        "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: "
        "self-signed certificate in certificate chain",
        request=request,
    )

    message = telemetry._transport_error_message(error)

    assert "system certificate trust store" in message
    assert "SSL_CERT_FILE" in message
    assert "install the issuing root CA" in message
    assert "Do not disable certificate verification" in message



def test_default_gateway_websocket_uses_verified_system_ca_context(monkeypatch):
    from websockets.sync import client as websocket_client

    sentinel_context = object()
    captured = {}

    def fake_connect(uri, **kwargs):
        captured["uri"] = uri
        captured.update(kwargs)
        return "websocket"

    monkeypatch.setattr(telemetry, "_create_verified_ssl_context", lambda: sentinel_context)
    monkeypatch.setattr(websocket_client, "connect", fake_connect)

    result = telemetry._default_websocket_connect(
        "wss://gateway.discord.gg/", open_timeout=10
    )

    assert result == "websocket"
    assert captured["ssl"] is sentinel_context
    assert captured["uri"] == "wss://gateway.discord.gg/"

def test_proxy_configuration_summary_reports_redacted_http_and_websocket_routes(monkeypatch):
    monkeypatch.setattr(
        telemetry,
        "getproxies",
        lambda: {"https": "http://system-user:system-secret@system-proxy.example:8080"},
    )
    # Clear all spellings before setting values: Windows environment keys
    # are case-insensitive, so deleting a lowercase alias after setenv would
    # also delete its uppercase counterpart.
    monkeypatch.delenv("HTTPS_PROXY", raising=False)
    monkeypatch.delenv("https_proxy", raising=False)
    monkeypatch.delenv("WSS_PROXY", raising=False)
    monkeypatch.delenv("wss_proxy", raising=False)
    monkeypatch.delenv("ALL_PROXY", raising=False)
    monkeypatch.delenv("all_proxy", raising=False)
    monkeypatch.setenv("HTTPS_PROXY", "http://env-user:env-secret@proxy.example:8080")
    monkeypatch.setenv("WSS_PROXY", "socks5h://ws-user:ws-secret@ws-proxy.example:1080")

    result = telemetry.proxy_configuration_summary()

    assert result["https"] == {"enabled": True, "source": "environment", "scheme": "http"}
    assert result["websocket"] == {"enabled": True, "source": "environment", "scheme": "socks5h"}
    assert result["direct_diagnostics"]["uses_proxy"] is False
    assert result["tls_verification"] == "required"
    redacted = repr(result)
    for secret in ("env-user", "env-secret", "ws-user", "ws-secret", "proxy.example"):
        assert secret not in redacted


def test_websocket_connect_explicitly_enables_library_proxy_discovery(monkeypatch):
    from websockets.sync import client as websocket_client

    captured = {}

    def fake_connect(uri, **kwargs):
        captured.update(kwargs)
        return "websocket"

    monkeypatch.setattr(websocket_client, "connect", fake_connect)
    result = telemetry._default_websocket_connect("wss://gateway.discord.gg/")

    assert result == "websocket"
    assert captured["proxy"] is True

def test_proxy_summary_distinguishes_http_environment_from_system_websocket_proxy(monkeypatch):
    # Clear both spellings before inspection; Windows environment keys are
    # case-insensitive. Keep the system proxy map populated to test the split.
    for name in ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy", "WSS_PROXY", "wss_proxy"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(
        telemetry,
        "getproxies",
        lambda: {"https": "http://system-proxy.example:8080"},
    )

    result = telemetry.proxy_configuration_summary()

    assert result["https"] == {"enabled": False, "source": "direct", "scheme": None}
    assert result["websocket"] == {"enabled": True, "source": "system", "scheme": "http"}



def test_discord_web_probe_retries_one_transient_response_read_timeout(monkeypatch):
    calls = 0
    target = next(item for item in telemetry.HTTP_TARGETS if item.id == "discord-web")

    def handler(request):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ReadTimeout("simulated stalled response", request=request)
        return httpx.Response(200, text="ok", request=request)

    monkeypatch.setattr(telemetry.time, "sleep", lambda _seconds: None)
    client = httpx.Client(transport=httpx.MockTransport(handler))
    probe, _payload = _probe_http(client, target, fake_resolver)

    assert calls == 2
    assert probe["status"] == "up"
    assert probe["request_attempts"] == 2
    assert probe["total_elapsed_ms"] >= probe["latency_ms"]


def test_gateway_connection_retries_one_transient_tls_handshake_timeout(monkeypatch):
    calls = 0
    monkeypatch.setattr(telemetry.time, "sleep", lambda _seconds: None)

    def flaky_connect(_uri, **_kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise TimeoutError("_ssl.c:1149: The handshake operation timed out")
        return FakeGateway()

    result = telemetry._probe_gateway(
        "wss://gateway.discord.gg/",
        fake_resolver,
        flaky_connect,
    )

    assert calls == 2
    assert result["status"] == "up"
    assert result["hello_received"] is True
    assert result["connect_attempts"] == 2



def test_gateway_connection_retries_tls_handshake_timeout_wrapped_as_oserror(monkeypatch):
    calls = 0
    monkeypatch.setattr(telemetry.time, "sleep", lambda _seconds: None)

    def flaky_connect(_uri, **_kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OSError("_ssl.c:1149: The handshake operation timed out")
        return FakeGateway()

    result = telemetry._probe_gateway(
        "wss://gateway.discord.gg/",
        fake_resolver,
        flaky_connect,
    )

    assert calls == 2
    assert result["status"] == "up"
    assert result["hello_received"] is True
    assert result["connect_attempts"] == 2


def test_gateway_certificate_validation_failure_is_not_retried(monkeypatch):
    import ssl

    calls = 0

    def rejected_connect(_uri, **_kwargs):
        nonlocal calls
        calls += 1
        raise ssl.SSLCertVerificationError(
            1,
            "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed",
        )

    result = telemetry._probe_gateway(
        "wss://gateway.discord.gg/",
        fake_resolver,
        rejected_connect,
    )

    assert calls == 1
    assert result["status"] == "down"
    assert result["connect_attempts"] == 1
    assert "certificate verification failed" in result["error"].casefold()

def test_gateway_tls_proxy_timeout_diagnostic_uses_wss_proxy_without_leaking_secrets(monkeypatch):
    monkeypatch.setattr(telemetry, "getproxies", lambda: {})
    monkeypatch.setenv("WSS_PROXY", "https://proxy-user:proxy-secret@proxy.example:443")

    message = telemetry._transport_error_message(
        TimeoutError("_ssl.c:1149: The handshake operation timed out"),
        transport="websocket",
    )

    assert "WSS_PROXY" in message
    assert "http://" in message
    assert "proxy-user" not in message
    assert "proxy-secret" not in message
    assert "proxy.example" not in message
