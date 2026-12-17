"""Prometheus text exposition for saved live telemetry."""

from __future__ import annotations

import math
from typing import Any

from . import __version__
from .telemetry import summarize_history


def _label(value: Any) -> str:
    text = str(value)
    # Prometheus labels are line-oriented. Preserve LF only so it can be
    # escaped below; replace CR, tabs and other control characters with spaces.
    text = "".join(character if character == "\n" or character.isprintable() else " " for character in text)
    return text.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _number(value: Any) -> str:
    numeric = float(value)
    if not math.isfinite(numeric):
        return "0"
    return f"{numeric:.6f}".rstrip("0").rstrip(".") or "0"


def render_vantage_prometheus(summaries: list[dict[str, Any]]) -> str:
    """Render bounded remote-agent RTT and availability rollups for Prometheus."""
    lines = [
        "# HELP discord_api_trace_vantage_samples Number of remote samples in the selected aggregation window.",
        "# TYPE discord_api_trace_vantage_samples gauge",
        "# HELP discord_api_trace_vantage_successful_samples Successful remote RTT samples in the selected aggregation window.",
        "# TYPE discord_api_trace_vantage_successful_samples gauge",
        "# HELP discord_api_trace_vantage_availability_percent Remote agent sample availability percentage.",
        "# TYPE discord_api_trace_vantage_availability_percent gauge",
        "# HELP discord_api_trace_vantage_rtt_avg_ms Mean measured RTT from a remote agent vantage point.",
        "# TYPE discord_api_trace_vantage_rtt_avg_ms gauge",
        "# HELP discord_api_trace_vantage_rtt_p50_ms Median measured RTT from a remote agent vantage point.",
        "# TYPE discord_api_trace_vantage_rtt_p50_ms gauge",
        "# HELP discord_api_trace_vantage_rtt_p95_ms P95 measured RTT from a remote agent vantage point.",
        "# TYPE discord_api_trace_vantage_rtt_p95_ms gauge",
        "# HELP discord_api_trace_vantage_rtt_min_ms Minimum measured RTT from a remote agent vantage point.",
        "# TYPE discord_api_trace_vantage_rtt_min_ms gauge",
        "# HELP discord_api_trace_vantage_rtt_max_ms Maximum measured RTT from a remote agent vantage point.",
        "# TYPE discord_api_trace_vantage_rtt_max_ms gauge",
        "# HELP discord_api_trace_vantage_packet_loss_percent_avg Mean per-sample packet loss percentage from a remote agent.",
        "# TYPE discord_api_trace_vantage_packet_loss_percent_avg gauge",
        "# HELP discord_api_trace_vantage_last_sample_timestamp_seconds Unix timestamp of the last remote sample.",
        "# TYPE discord_api_trace_vantage_last_sample_timestamp_seconds gauge",
    ]
    numeric_metrics = (
        ("discord_api_trace_vantage_samples", "samples"),
        ("discord_api_trace_vantage_successful_samples", "successful_samples"),
        ("discord_api_trace_vantage_availability_percent", "availability_pct"),
        ("discord_api_trace_vantage_rtt_avg_ms", "rtt_avg_ms"),
        ("discord_api_trace_vantage_rtt_p50_ms", "rtt_p50_ms"),
        ("discord_api_trace_vantage_rtt_p95_ms", "rtt_p95_ms"),
        ("discord_api_trace_vantage_rtt_min_ms", "rtt_min_ms"),
        ("discord_api_trace_vantage_rtt_max_ms", "rtt_max_ms"),
        ("discord_api_trace_vantage_packet_loss_percent_avg", "packet_loss_pct_avg"),
    )

    for summary in summaries:
        if not isinstance(summary, dict):
            continue
        labels = (
            f'node="{_label(summary.get("node_id", "unknown"))}",'
            f'reported_region="{_label(summary.get("region", "unspecified"))}",'
            f'target="{_label(summary.get("target", "unknown"))}",'
            f'transport="{_label(summary.get("transport", "unknown"))}"'
        )
        for metric, field in numeric_metrics:
            value = summary.get(field)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                continue
            if math.isfinite(float(value)):
                lines.append(f"{metric}{{{labels}}} {_number(value)}")

        last_seen = summary.get("last_seen")
        if isinstance(last_seen, str):
            from datetime import datetime, timezone

            try:
                parsed = datetime.fromisoformat(last_seen.replace("Z", "+00:00"))
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                lines.append(
                    "discord_api_trace_vantage_last_sample_timestamp_seconds"
                    f'{{{labels}}} {parsed.timestamp():.3f}'
                )
            except (TypeError, ValueError, OverflowError):
                pass

    return "\n".join(lines) + "\n"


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
            "# HELP discord_api_trace_probe_retry_after_seconds Upstream-requested delay after an HTTP rate limit response.",
            "# TYPE discord_api_trace_probe_retry_after_seconds gauge",
            "# HELP discord_api_trace_http_request_attempts Number of local HTTP attempts used for the most recent probe request.",
            "# TYPE discord_api_trace_http_request_attempts gauge",
            "# HELP discord_api_trace_http_response_status_code HTTP response status code from the most recent probe request.",
            "# TYPE discord_api_trace_http_response_status_code gauge",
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
        request_attempts = probe.get("request_attempts")
        if isinstance(request_attempts, int) and not isinstance(request_attempts, bool) and request_attempts >= 1:
            lines.append(
                f'discord_api_trace_http_request_attempts{{probe="{probe_id}"}} {request_attempts}'
            )
        http_status = probe.get("http_status")
        if isinstance(http_status, int) and not isinstance(http_status, bool) and 100 <= http_status <= 599:
            lines.append(
                f'discord_api_trace_http_response_status_code{{probe="{probe_id}"}} {http_status}'
            )
        retry_after = probe.get("retry_after_seconds")
        if (
            isinstance(retry_after, (int, float))
            and not isinstance(retry_after, bool)
            and math.isfinite(float(retry_after))
            and retry_after >= 0
        ):
            lines.append(
                f'discord_api_trace_probe_retry_after_seconds{{probe="{probe_id}"}} '
                f'{_number(retry_after)}'
            )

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
