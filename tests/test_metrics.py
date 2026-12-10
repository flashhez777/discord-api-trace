from discord_api_trace.metrics import render_prometheus


def test_prometheus_export_contains_probe_health_latency_and_availability():
    state = {
        "telemetry_latest": {
            "overall": "degraded",
            "timestamp": "2026-12-10T00:00:00+00:00",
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
                "timestamp": "2026-12-10T00:00:00+00:00",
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
