from discord_api_trace.gui import dashboard_probe_row, diagnostic_probe_row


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
