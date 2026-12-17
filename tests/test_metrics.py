from datetime import datetime, timezone

from discord_api_trace.metrics import render_prometheus, render_vantage_prometheus


def test_prometheus_export_contains_probe_health_latency_and_availability():
    sample_time = datetime.now(timezone.utc).isoformat()
    state = {
        "telemetry_latest": {
            "overall": "degraded",
            "timestamp": sample_time,
            "probes": [
                {"id": "discord-web", "status": "up", "latency_ms": 125.5},
                {"id": "discord-api", "status": "cached", "latency_ms": None},
                {"id": "discord-gateway", "status": "down", "latency_ms": 3000.0, "ping_rtt_ms": 42.5},
            ],
            "status_page": {
                "status": {"indicator": "minor"},
                "components": [
                    {
                        "id": "voice-fra",
                        "name": 'Frankfurt "Voice"',
                        "group_name": "Voice",
                        "scope": "region",
                        "status": "partial_outage",
                    }
                ],
            },
        },
        "telemetry_history": [
            {
                "timestamp": sample_time,
                "probes": [
                    {"id": "discord-web", "status": "up", "latency_ms": 100.0},
                    {"id": "discord-gateway", "status": "down", "latency_ms": 3000.0},
                ],
            }
        ],
    }

    output = render_prometheus(state)

    assert 'discord_api_trace_probe_state{probe="discord-web",state="up"} 1' in output
    assert 'discord_api_trace_probe_latency_ms{probe="discord-web"} 125.5' in output
    assert "discord_api_trace_gateway_ping_rtt_ms 42.5" in output
    assert 'discord_api_trace_probe_state{probe="discord-api",state="cached"} 1' in output
    assert 'discord_api_trace_statuspage_indicator{indicator="minor"} 1' in output
    component_metric = next(
        line for line in output.splitlines()
        if line.startswith("discord_api_trace_statuspage_component_status{")
    )
    assert 'component_name="Frankfurt \\"Voice\\""' in component_metric
    assert component_metric.endswith(" 0.25")
    assert 'discord_api_trace_probe_availability_percent_24h{probe="discord-web"} 100' in output


def test_prometheus_export_handles_empty_state():
    output = render_prometheus({})

    assert output.endswith("\n")
    assert "# TYPE discord_api_trace_info gauge" in output
    assert 'discord_api_trace_info{version="' in output


def test_prometheus_export_exposes_tcp_connect_rtt_and_packet_loss():
    state = {
        "telemetry_latest": {
            "overall": "operational",
            "timestamp": "2026-12-10T00:00:00+00:00",
            "probes": [
                {
                    "id": "discord-web",
                    "status": "up",
                    "latency_ms": 80.0,
                    "tcp_connect": {
                        "avg_ms": 22.5,
                        "min_ms": 20.0,
                        "max_ms": 25.0,
                        "packet_loss_pct": 10.0,
                    },
                }
            ],
            "status_page": {"status": {"indicator": "none"}, "components": []},
        },
        "telemetry_history": [],
    }

    output = render_prometheus(state)

    assert 'discord_api_trace_probe_tcp_connect_ms{probe="discord-web"} 22.5' in output
    assert 'discord_api_trace_probe_tcp_packet_loss_percent{probe="discord-web"} 10' in output



def test_prometheus_export_contains_remote_vantage_latency_and_location_metrics():
    output = render_vantage_prometheus(
        [
            {
                "node_id": "eu-frankfurt-1",
                "region": "Frankfurt",
                "region_source": "agent_reported",
                "target": "gateway",
                "transport": "icmp_echo",
                "samples": 100,
                "successful_samples": 98,
                "availability_pct": 98.0,
                "rtt_avg_ms": 24.5,
                "rtt_p50_ms": 23.0,
                "rtt_p95_ms": 39.5,
                "rtt_min_ms": 18.0,
                "rtt_max_ms": 72.0,
                "packet_loss_pct_avg": 2.0,
                "last_seen": "2026-12-10T07:40:00.000+00:00",
            }
        ]
    )

    assert 'discord_api_trace_vantage_availability_percent{node="eu-frankfurt-1",reported_region="Frankfurt",target="gateway",transport="icmp_echo"} 98' in output
    assert 'discord_api_trace_vantage_rtt_avg_ms{node="eu-frankfurt-1",reported_region="Frankfurt",target="gateway",transport="icmp_echo"} 24.5' in output
    assert "discord_api_trace_vantage_rtt_p95_ms" in output
    assert "discord_api_trace_vantage_packet_loss_percent_avg" in output
    assert "discord_api_trace_vantage_last_sample_timestamp_seconds" in output


def test_prometheus_vantage_labels_are_escaped():
    output = render_vantage_prometheus(
        [
            {
                "node_id": 'node-"one"',
                "region": "EU\\West\nFrankfurt",
                "target": "gateway",
                "transport": "icmp_echo",
                "samples": 1,
                "successful_samples": 1,
                "availability_pct": 100.0,
                "rtt_avg_ms": 1.0,
                "rtt_p50_ms": 1.0,
                "rtt_p95_ms": 1.0,
                "rtt_min_ms": 1.0,
                "rtt_max_ms": 1.0,
                "packet_loss_pct_avg": 0.0,
                "last_seen": "2026-12-10T07:40:00.000+00:00",
            }
        ]
    )

    assert 'node="node-\\\"one\\\""' in output
    assert 'reported_region="EU\\\\West\\nFrankfurt"' in output



def test_prometheus_export_sanitizes_control_characters_in_statuspage_labels():
    state = {
        "telemetry_latest": {
            "overall": "degraded",
            "timestamp": "2026-12-16T00:00:00+00:00",
            "probes": [],
            "status_page": {
                "status": {"indicator": "none"},
                "components": [
                    {
                        "id": "voice-eu",
                        "name": "Voice\r# HELP injected 1\tEU",
                        "group_name": "Voice",
                        "scope": "region",
                        "status": "operational",
                    }
                ],
            },
        },
        "telemetry_history": [],
    }

    output = render_prometheus(state)
    component_line = next(
        line for line in output.splitlines()
        if line.startswith("discord_api_trace_statuspage_component_status{")
    )

    assert "\r" not in output
    assert "\t" not in output
    assert 'component_name="Voice # HELP injected 1 EU"' in component_line
    assert not any(line.startswith("# HELP injected") for line in output.splitlines())



def test_prometheus_export_exposes_latest_discord_rate_limit_retry_delay():
    state = {
        "telemetry_latest": {
            "overall": "degraded",
            "timestamp": "2026-12-11T00:00:00+00:00",
            "probes": [
                {
                    "id": "discord-api",
                    "status": "degraded",
                    "retry_after_seconds": 4.25,
                    "rate_limit": {
                        "bucket": "api-bucket",
                        "scope": "global",
                        "reset_after_seconds": 64.57,
                    },
                }
            ],
            "status_page": {"status": {"indicator": "none"}, "components": []},
        },
        "telemetry_history": [],
    }

    output = render_prometheus(state)

    assert 'discord_api_trace_probe_retry_after_seconds{probe="discord-api"} 4.25' in output



def test_prometheus_export_exposes_http_request_attempt_and_status_metrics():
    state = {
        "telemetry_latest": {
            "overall": "operational",
            "timestamp": "2026-12-17T00:00:00+00:00",
            "probes": [
                {
                    "id": "discord-api",
                    "status": "up",
                    "request_attempts": 2,
                    "http_status": 200,
                }
            ],
            "status_page": {"status": {"indicator": "none"}, "components": []},
        },
        "telemetry_history": [],
    }

    output = render_prometheus(state)

    assert 'discord_api_trace_http_request_attempts{probe="discord-api"} 2' in output
    assert 'discord_api_trace_http_response_status_code{probe="discord-api"} 200' in output
