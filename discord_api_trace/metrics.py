"""Prometheus text exposition for saved live telemetry."""

from __future__ import annotations

import math
from typing import Any

from . import __version__
from .telemetry import summarize_history


def _label(value: Any) -> str:
    text = str(value)
    return text.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _number(value: Any) -> str:
    numeric = float(value)
    if not math.isfinite(numeric):
        return "0"
    return f"{numeric:.6f}".rstrip("0").rstrip(".") or "0"


def render_prometheus(state: dict[str, Any]) -> str:
    """Render a self-contained Prometheus text-format snapshot."""
    lines = [
        "# HELP discord_api_trace_info Build information.",
        "# TYPE discord_api_trace_info gauge",
        f'discord_api_trace_info{{version="{_label(__version__)}"}} 1',
    ]
    latest = state.get("telemetry_latest") or {}
    if not isinstance(latest, dict) or not latest:
        return "\n".join(lines) + "\n"

    lines.extend(
        [
            "# HELP discord_api_trace_overall_status Current overall monitor state (one-hot).",
            "# TYPE discord_api_trace_overall_status gauge",
            f'discord_api_trace_overall_status{{status="{_label(latest.get("overall", "unknown"))}"}} 1',
            "# HELP discord_api_trace_last_sample_timestamp_seconds Unix timestamp of the latest telemetry sample.",
            "# TYPE discord_api_trace_last_sample_timestamp_seconds gauge",
        ]
    )
    timestamp = latest.get("timestamp")
    if timestamp:
        from datetime import datetime

        try:
            parsed = datetime.fromisoformat(str(timestamp).replace("Z", "+00:00"))
            lines.append(
                f"discord_api_trace_last_sample_timestamp_seconds {parsed.timestamp():.3f}"
            )
        except ValueError:
            pass

    lines.extend(
        [
            "# HELP discord_api_trace_probe_state Probe state (one-hot; cached is not a live check).",
            "# TYPE discord_api_trace_probe_state gauge",
            "# HELP discord_api_trace_probe_up Probe reachability (1 up, 0 down, 0.5 degraded).",
            "# TYPE discord_api_trace_probe_up gauge",
            "# HELP discord_api_trace_probe_latency_ms HTTP request or Gateway connect-to-Hello duration in milliseconds.",
            "# TYPE discord_api_trace_probe_latency_ms gauge",
            "# HELP discord_api_trace_probe_tcp_connect_ms Direct local TCP connect handshake duration to the resolved service edge on port 443.",
            "# TYPE discord_api_trace_probe_tcp_connect_ms gauge",
            "# HELP discord_api_trace_probe_tcp_packet_loss_percent Failed direct TCP connect samples as a percentage.",
            "# TYPE discord_api_trace_probe_tcp_packet_loss_percent gauge",
            "# HELP discord_api_trace_gateway_ping_rtt_ms Gateway WebSocket Ping/Pong round-trip in milliseconds.",
            "# TYPE discord_api_trace_gateway_ping_rtt_ms gauge",
        ]
    )
    for probe in latest.get("probes", []):
        if not isinstance(probe, dict):
            continue
        probe_id = _label(probe.get("id", "unknown"))
        status = str(probe.get("status", "unknown"))
        lines.append(
            f'discord_api_trace_probe_state{{probe="{probe_id}",state="{_label(status)}"}} 1'
        )
        if status != "cached":
            up_value = {"up": 1, "degraded": 0.5, "down": 0}.get(status)
            if up_value is not None:
                lines.append(f'discord_api_trace_probe_up{{probe="{probe_id}"}} {_number(up_value)}')
        latency = probe.get("latency_ms")
        if isinstance(latency, (int, float)) and math.isfinite(float(latency)):
            lines.append(
                f'discord_api_trace_probe_latency_ms{{probe="{probe_id}"}} {_number(latency)}'
            )
        tcp = probe.get("tcp_connect") or {}
        tcp_avg = tcp.get("avg_ms")
        if isinstance(tcp_avg, (int, float)) and math.isfinite(float(tcp_avg)):
            lines.append(
                f'discord_api_trace_probe_tcp_connect_ms{{probe="{probe_id}"}} {_number(tcp_avg)}'
            )
        packet_loss = tcp.get("packet_loss_pct")
        if isinstance(packet_loss, (int, float)) and math.isfinite(float(packet_loss)):
            lines.append(
                f'discord_api_trace_probe_tcp_packet_loss_percent{{probe="{probe_id}"}} {_number(packet_loss)}'
            )
        ping_rtt = probe.get("ping_rtt_ms")
        if isinstance(ping_rtt, (int, float)) and math.isfinite(float(ping_rtt)):
            lines.append(f"discord_api_trace_gateway_ping_rtt_ms {_number(ping_rtt)}")

    status_page = latest.get("status_page") or {}
    indicator = str((status_page.get("status") or {}).get("indicator", "unknown"))
    indicator_value = {"none": 0, "minor": 1, "major": 2, "critical": 3}.get(indicator, -1)
    lines.extend(
        [
            "# HELP discord_api_trace_statuspage_indicator Discord Statuspage indicator (none=0, minor=1, major=2, critical=3, unknown=-1).",
            "# TYPE discord_api_trace_statuspage_indicator gauge",
            f'discord_api_trace_statuspage_indicator{{indicator="{_label(indicator)}"}} {indicator_value}',
            "# HELP discord_api_trace_statuspage_component_status Discord-published component state (operational=1, degraded=0.5, partial=0.25, outage=0).",
            "# TYPE discord_api_trace_statuspage_component_status gauge",
        ]
    )
    component_values = {
        "operational": 1,
        "degraded_performance": 0.5,
        "partial_outage": 0.25,
        "major_outage": 0,
        "under_maintenance": -1,
        "unknown": -1,
    }
    for component in status_page.get("components", []):
        if not isinstance(component, dict):
            continue
        component_status = str(component.get("status", "unknown"))
        component_value = component_values.get(component_status, -1)
        lines.append(
            "discord_api_trace_statuspage_component_status"
            f'{{component_id="{_label(component.get("id", ""))}",'
            f'component_name="{_label(component.get("name", ""))}",'
            f'group="{_label(component.get("group_name") or "Core services")}",'
            f'scope="{_label(component.get("scope", "service"))}",'
            f'status="{_label(component_status)}"}} {component_value}'
        )

    rollups = summarize_history(state.get("telemetry_history", []), hours=24)
    lines.extend(
        [
            "# HELP discord_api_trace_probe_availability_percent_24h Sample-based local probe availability over the previous 24 hours.",
            "# TYPE discord_api_trace_probe_availability_percent_24h gauge",
            "# HELP discord_api_trace_probe_latency_p50_ms_24h Sample-based local probe p50 latency over the previous 24 hours.",
            "# TYPE discord_api_trace_probe_latency_p50_ms_24h gauge",
            "# HELP discord_api_trace_probe_latency_p95_ms_24h Sample-based local probe p95 latency over the previous 24 hours.",
            "# TYPE discord_api_trace_probe_latency_p95_ms_24h gauge",
            "# HELP discord_api_trace_probe_tcp_connect_p50_ms_24h Sample-based direct TCP connect RTT p50 over the previous 24 hours.",
            "# TYPE discord_api_trace_probe_tcp_connect_p50_ms_24h gauge",
            "# HELP discord_api_trace_probe_tcp_connect_p95_ms_24h Sample-based direct TCP connect RTT p95 over the previous 24 hours.",
            "# TYPE discord_api_trace_probe_tcp_connect_p95_ms_24h gauge",
            "# HELP discord_api_trace_probe_tcp_packet_loss_percent_24h Average direct TCP connect sample loss over the previous 24 hours.",
            "# TYPE discord_api_trace_probe_tcp_packet_loss_percent_24h gauge",
            "# HELP discord_api_trace_gateway_ping_rtt_p50_ms_24h Gateway WebSocket Ping/Pong RTT p50 over the previous 24 hours.",
            "# TYPE discord_api_trace_gateway_ping_rtt_p50_ms_24h gauge",
            "# HELP discord_api_trace_gateway_ping_rtt_p95_ms_24h Gateway WebSocket Ping/Pong RTT p95 over the previous 24 hours.",
            "# TYPE discord_api_trace_gateway_ping_rtt_p95_ms_24h gauge",
        ]
    )
    for probe_id, values in sorted(rollups.items()):
        label = _label(probe_id)
        lines.append(
            f'discord_api_trace_probe_availability_percent_24h{{probe="{label}"}} '
            f'{_number(values["availability_pct"])}'
        )
        for metric, field in (
            ("discord_api_trace_probe_latency_p50_ms_24h", "latency_ms_p50"),
            ("discord_api_trace_probe_latency_p95_ms_24h", "latency_ms_p95"),
            ("discord_api_trace_probe_tcp_connect_p50_ms_24h", "tcp_connect_ms_p50"),
            ("discord_api_trace_probe_tcp_connect_p95_ms_24h", "tcp_connect_ms_p95"),
            ("discord_api_trace_probe_tcp_packet_loss_percent_24h", "tcp_packet_loss_pct_avg"),
            ("discord_api_trace_gateway_ping_rtt_p50_ms_24h", "ping_rtt_ms_p50"),
            ("discord_api_trace_gateway_ping_rtt_p95_ms_24h", "ping_rtt_ms_p95"),
        ):
            value = values.get(field)
            if isinstance(value, (int, float)):
                lines.append(f'{metric}{{probe="{label}"}} {_number(value)}')

    return "\n".join(lines) + "\n"
