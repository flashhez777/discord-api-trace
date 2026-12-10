"""Direct TCP-connect latency measurements for public Discord service edges.

These measurements time a real local TCP three-way connection handshake to a
resolved endpoint on port 443. They are not ICMP echo measurements and do not
represent a remote/global vantage point.
"""

from __future__ import annotations

import ctypes
import ipaddress
import math
import os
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
    """Measure direct TCP-connect RTT using resolver order with address failover.

    A sample succeeds when any resolved address completes a TCP handshake.
    If the preferred address fails, the remaining resolver-returned addresses
    are tried in order. RTT records the successful address's handshake duration;
    fallback attempts and errors are retained separately.
    """
    if not host or not isinstance(host, str):
        raise ValueError("host must be a non-empty hostname")
    if not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValueError("port must be between 1 and 65535")
    if not isinstance(samples, int) or not 1 <= samples <= 10:
        raise ValueError("samples must be between 1 and 10")
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("timeout must be finite and positive")

    candidates = list(dict.fromkeys(str(address) for address in (addresses or []) if address))
    if not candidates:
        return {
            "status": "unknown",
            "transport": "direct_tcp_connect",
            "host": host,
            "port": port,
            "address": None,
            "addresses_tried": [],
            "attempts": 0,
            "successes": 0,
            "fallback_attempts": 0,
            "fallback_errors": [],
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

    connect = connector or socket.create_connection
    latencies: list[float] = []
    successful_addresses: list[str] = []
    errors: list[dict[str, Any]] = []
    fallback_errors: list[dict[str, Any]] = []
    addresses_tried: list[str] = []
    fallback_attempts = 0

    for sample_number in range(1, samples + 1):
        sample_success = False
        sample_errors: list[str] = []
        for address_index, address in enumerate(candidates):
            if address_index:
                fallback_attempts += 1
            if address not in addresses_tried:
                addresses_tried.append(address)
            started = time.perf_counter()
            connection: Any = None
            try:
                connection = connect((address, port), timeout=timeout)
                elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
                latencies.append(max(0.0, elapsed_ms))
                successful_addresses.append(address)
                sample_success = True
                break
            except (OSError, TimeoutError) as exc:
                message = str(exc)[:300]
                sample_errors.append(f"{address}: {message}")
                fallback_errors.append(
                    {"sample": sample_number, "address": address, "error": message}
                )
            finally:
                if connection is not None:
                    try:
                        connection.close()
                    except OSError:
                        pass

        if not sample_success:
            errors.append(
                {
                    "sample": sample_number,
                    "error": "; ".join(sample_errors) or "All resolved addresses failed",
                }
            )

    attempts = samples
    successes = len(latencies)
    loss_pct = round((attempts - successes) / attempts * 100, 2)
    differences = [
        abs(current - previous)
        for previous, current in zip(latencies, latencies[1:])
    ]
    error_text = "; ".join(item["error"] for item in errors[:2]) or None
    most_used_address = (
        max(dict.fromkeys(successful_addresses), key=successful_addresses.count)
        if successful_addresses else None
    )

    return {
        "status": "up" if successes else "down",
        "transport": "direct_tcp_connect",
        "host": host,
        "port": port,
        "address": most_used_address,
        "addresses_tried": addresses_tried,
        "attempts": attempts,
        "successes": successes,
        "fallback_attempts": fallback_attempts,
        "fallback_errors": fallback_errors,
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



def _windows_icmp_echo(address: str, timeout: float) -> float:
    """Send one IPv4 Echo using Windows IP Helper (no raw-socket privilege needed)."""
    if os.name != "nt":
        raise OSError("Windows IP Helper ICMP API is unavailable on this platform")

    from ctypes import wintypes

    # IcmpSendEcho returns ICMP_ECHO_REPLY32 on 64-bit Windows. Its
    # pointer members are 32-bit ABI fields even when this Python process is
    # 64-bit; using native c_void_p here would misalign the reply structure.
    class IpOptionInformation32(ctypes.Structure):
        _fields_ = [
            ("Ttl", ctypes.c_ubyte),
            ("Tos", ctypes.c_ubyte),
            ("Flags", ctypes.c_ubyte),
            ("OptionsSize", ctypes.c_ubyte),
            ("OptionsData", ctypes.c_uint32),
        ]

    class IcmpEchoReply32(ctypes.Structure):
        _fields_ = [
            ("Address", wintypes.ULONG),
            ("Status", wintypes.ULONG),
            ("RoundTripTime", wintypes.ULONG),
            ("DataSize", wintypes.USHORT),
            ("Reserved", wintypes.USHORT),
            ("Data", ctypes.c_uint32),
            ("Options", IpOptionInformation32),
        ]

    iphlpapi = ctypes.WinDLL("iphlpapi.dll", use_last_error=True)
    create_handle = iphlpapi.IcmpCreateFile
    create_handle.argtypes = []
    create_handle.restype = wintypes.HANDLE

    close_handle = iphlpapi.IcmpCloseHandle
    close_handle.argtypes = [wintypes.HANDLE]
    close_handle.restype = wintypes.BOOL

    send_echo = iphlpapi.IcmpSendEcho
    send_echo.argtypes = [
        wintypes.HANDLE,
        wintypes.ULONG,
        ctypes.c_void_p,
        wintypes.WORD,
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
    ]
    send_echo.restype = wintypes.DWORD

    handle = create_handle()
    invalid_handle = ctypes.c_void_p(-1).value
    if not handle or handle == invalid_handle:
        error_code = ctypes.get_last_error()
        raise OSError(error_code, f"IcmpCreateFile failed (Windows error {error_code})")

    payload = ctypes.create_string_buffer(b"discord-api-trace")
    reply_buffer = ctypes.create_string_buffer(ctypes.sizeof(IcmpEchoReply32) + 128)
    destination = wintypes.ULONG.from_buffer_copy(socket.inet_aton(address)).value
    timeout_ms = max(1, min(30_000, int(math.ceil(timeout * 1000))))

    try:
        replies = send_echo(
            handle,
            destination,
            ctypes.cast(payload, ctypes.c_void_p),
            len(payload.raw) - 1,
            None,
            ctypes.cast(reply_buffer, ctypes.c_void_p),
            ctypes.sizeof(reply_buffer),
            timeout_ms,
        )
        if not replies:
            error_code = ctypes.get_last_error()
            if error_code == 11010:
                raise TimeoutError("ICMP echo request timed out")
            raise OSError(error_code, f"IcmpSendEcho failed (Windows error {error_code})")

        reply = ctypes.cast(
            reply_buffer,
            ctypes.POINTER(IcmpEchoReply32),
        ).contents
        if reply.Status != 0:
            raise OSError(
                int(reply.Status),
                f"ICMP reply returned IP status {int(reply.Status)}",
            )
        return float(reply.RoundTripTime)
    finally:
        close_handle(handle)


def probe_icmp_echo(
    host: str,
    *,
    addresses: Sequence[str] | None,
    samples: int = 3,
    timeout: float = 1.5,
    sender: Callable[[str, float], float] | None = None,
) -> dict[str, Any]:
    """Measure true IPv4 ICMP Echo RTT when the platform permits it.

    On Windows this uses the native IcmpSendEcho IP Helper API. Other platforms
    report ICMP as unsupported in this release so automatic mode can use the
    explicitly labelled direct-TCP fallback instead of requiring raw-socket
    privileges. The injectable sender boundary keeps tests deterministic.
    """
    if not host or not isinstance(host, str):
        raise ValueError("host must be a non-empty hostname")
    if not isinstance(samples, int) or isinstance(samples, bool) or not 1 <= samples <= 10:
        raise ValueError("samples must be between 1 and 10")
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("timeout must be finite and positive")

    ipv4_addresses: list[str] = []
    for address in addresses or []:
        try:
            candidate = ipaddress.ip_address(str(address))
        except ValueError:
            continue
        if candidate.version == 4:
            normalized = str(candidate)
            if normalized not in ipv4_addresses:
                ipv4_addresses.append(normalized)

    if not ipv4_addresses:
        return {
            "status": "unknown",
            "transport": "icmp_echo",
            "host": host,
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
            "error": "No IPv4 address was resolved for ICMP Echo",
        }

    if sender is None and os.name != "nt":
        return {
            "status": "unknown",
            "transport": "icmp_echo",
            "host": host,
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
            "error": "Native ICMP Echo is implemented through Windows IP Helper; use auto/TCP mode on this platform",
        }

    echo_sender = sender or _windows_icmp_echo
    selected_address = ipv4_addresses[0]
    latencies: list[float] = []
    errors: list[dict[str, Any]] = []

    for sample_number in range(1, samples + 1):
        try:
            value = float(echo_sender(selected_address, timeout))
            if not math.isfinite(value) or value < 0:
                raise ValueError("ICMP sender returned an invalid RTT")
            latencies.append(round(value, 2))
        except (OSError, TimeoutError, ValueError) as exc:
            errors.append({"sample": sample_number, "error": str(exc)[:300]})

    attempts = samples
    successes = len(latencies)
    differences = [
        abs(current - previous)
        for previous, current in zip(latencies, latencies[1:])
    ]
    return {
        "status": "up" if successes else "down",
        "transport": "icmp_echo",
        "host": host,
        "address": selected_address,
        "attempts": attempts,
        "successes": successes,
        "packet_loss_pct": round((attempts - successes) / attempts * 100, 2),
        "samples_ms": latencies,
        "min_ms": round(min(latencies), 2) if latencies else None,
        "avg_ms": round(mean(latencies), 2) if latencies else None,
        "median_ms": round(median(latencies), 2) if latencies else None,
        "max_ms": round(max(latencies), 2) if latencies else None,
        "jitter_ms": round(mean(differences), 2) if differences else (0.0 if latencies else None),
        "errors": errors,
        "error": "; ".join(item["error"] for item in errors[:2]) or None,
    }
