"""Direct TCP-connect latency measurements for public Discord service edges.

These measurements time a real local TCP three-way connection handshake to a
resolved endpoint on port 443. They are not ICMP echo measurements and do not
represent a remote/global vantage point.
"""

from __future__ import annotations

import socket
import time
from statistics import mean, median
from typing import Any, Callable, Sequence


def probe_tcp_connect(
    host: str,
    *,
    addresses: Sequence[str] | None,
    port: int = 443,
    samples: int = 3,
    timeout: float = 1.5,
    connector: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Measure direct TCP connect RTT to the first resolver-preferred address.

    Each successful socket.create_connection completion represents a completed
    TCP connection handshake. The socket is immediately closed. The caller
    owns DNS resolution so probes can retain the exact selected address.
    """
    if not host or not isinstance(host, str):
        raise ValueError("host must be a non-empty hostname")
    if not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValueError("port must be between 1 and 65535")
    if not isinstance(samples, int) or not 1 <= samples <= 10:
        raise ValueError("samples must be between 1 and 10")
    if timeout <= 0:
        raise ValueError("timeout must be positive")

    candidates = [str(address) for address in (addresses or []) if address]
    if not candidates:
        return {
            "status": "unknown",
            "transport": "direct_tcp_connect",
            "host": host,
            "port": port,
            "address": None,
            "attempts": 0,
            "successes": 0,
            "packet_loss_pct": None,
            "samples_ms": [],
            "min_ms": None,
            "avg_ms": None,
            "median_ms": None,
            "max_ms": None,
            "jitter_ms": None,
            "errors": [],
            "error": "No resolved address available for TCP connect measurement",
        }

    selected_address = candidates[0]
    connect = connector or socket.create_connection
    latencies: list[float] = []
    errors: list[dict[str, Any]] = []

    for sample_number in range(1, samples + 1):
        started = time.perf_counter()
        connection: Any = None
        try:
            connection = connect((selected_address, port), timeout=timeout)
            elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
            latencies.append(max(0.0, elapsed_ms))
        except (OSError, TimeoutError) as exc:
            errors.append({"sample": sample_number, "error": str(exc)[:300]})
        finally:
            if connection is not None:
                try:
                    connection.close()
                except OSError:
                    pass

    attempts = samples
    successes = len(latencies)
    loss_pct = round((attempts - successes) / attempts * 100, 2)
    differences = [
        abs(current - previous)
        for previous, current in zip(latencies, latencies[1:])
    ]
    error_text = "; ".join(item["error"] for item in errors[:2]) or None

    return {
        "status": "up" if successes else "down",
        "transport": "direct_tcp_connect",
        "host": host,
        "port": port,
        "address": selected_address,
        "attempts": attempts,
        "successes": successes,
        "packet_loss_pct": loss_pct,
        "samples_ms": latencies,
        "min_ms": round(min(latencies), 2) if latencies else None,
        "avg_ms": round(mean(latencies), 2) if latencies else None,
        "median_ms": round(median(latencies), 2) if latencies else None,
        "max_ms": round(max(latencies), 2) if latencies else None,
        "jitter_ms": round(mean(differences), 2) if differences else (0.0 if latencies else None),
        "errors": errors,
        "error": error_text,
    }
