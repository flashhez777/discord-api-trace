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
import re
import socket
import subprocess
import sys
import time
from statistics import mean, median
from typing import Any, Callable, Sequence




_PING_TIME_PATTERN = re.compile(
    r"\\btime\\s*([=<])\\s*(\\d+(?:[.,]\\d+)?)\\s*ms\\b",
    re.IGNORECASE,
)


def _parse_ping_rtt(output: str) -> float | None:
    """Extract the reported ICMP Echo RTT from common Windows, iputils and macOS output."""
    matches = list(_PING_TIME_PATTERN.finditer(output or ""))
    if not matches:
        return None
    operator, raw_value = matches[-1].groups()
    value = float(raw_value.replace(",", "."))
    # Windows commonly reports only the upper bound as "time<1ms".
    # Use the midpoint of that interval, rather than inventing a zero RTT.
    return round(value / 2.0 if operator == "<" else value, 3)


def _ping_command_args(
    address: str,
    timeout: float,
    *,
    platform_name: str | None = None,
) -> list[str]:
    """Build shell-free, OS-specific ping arguments for a numeric IP address."""
    ip = ipaddress.ip_address(address)
    platform_name = platform_name or ("win32" if os.name == "nt" else sys.platform)
    timeout_ms = max(1, min(30_000, int(math.ceil(timeout * 1000))))

    if platform_name.startswith("win"):
        args = ["ping"]
        if ip.version == 6:
            args.append("-6")
        return [*args, "-n", "1", "-w", str(timeout_ms), str(ip)]

    if platform_name == "darwin":
        executable = "ping6" if ip.version == 6 else "ping"
        return [executable, "-n", "-c", "1", "-W", str(timeout_ms), str(ip)]

    timeout_seconds = max(1, int(math.ceil(timeout)))
    return [
        "ping",
        "-6" if ip.version == 6 else "-4",
        "-n",
        "-c",
        "1",
        "-W",
        str(timeout_seconds),
        "-w",
        str(timeout_seconds + 1),
        str(ip),
    ]


def _system_ping_echo(
    address: str,
    timeout: float,
    *,
    platform_name: str | None = None,
    runner: Callable[..., Any] | None = None,
) -> float:
    """Run the platform ping executable and return its reported Echo RTT."""
    command = _ping_command_args(address, timeout, platform_name=platform_name)
    run = runner or subprocess.run
    environment = os.environ.copy()
    environment["LC_ALL"] = "C"
    environment["LANG"] = "C"
    kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": max(1.0, timeout + 1.0),
        "check": False,
        "env": environment,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    try:
        completed = run(command, **kwargs)
    except subprocess.TimeoutExpired as exc:
        raise TimeoutError(f"ICMP ping process timed out for {address}") from exc
    except FileNotFoundError as exc:
        raise OSError("The system ping executable is not available") from exc

    output = "\\n".join(
        part for part in (getattr(completed, "stdout", ""), getattr(completed, "stderr", ""))
        if part
    )
    rtt = _parse_ping_rtt(output)
    if completed.returncode != 0 or rtt is None:
        detail = " ".join(output.split())[:240] or f"ping exited with status {completed.returncode}"
        raise OSError(f"ICMP Echo failed for {address}: {detail}")
    return rtt


def _default_icmp_sender(address: str, timeout: float) -> float:
    """Use Windows IP Helper for IPv4 and the native ping utility elsewhere."""
    ip = ipaddress.ip_address(address)
    if os.name == "nt" and ip.version == 4:
        return _windows_icmp_echo(str(ip), timeout)
    return _system_ping_echo(str(ip), timeout)


def _adjacent_jitter(samples: Sequence[float | None]) -> float | None:
    """Mean absolute RTT change between adjacent successful attempts only."""
    differences = [
        abs(current - previous)
        for previous, current in zip(samples, samples[1:])
        if previous is not None and current is not None
    ]
    return round(mean(differences), 2) if differences else (0.0 if any(x is not None for x in samples) else None)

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
    sample_latencies: list[float | None] = []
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
                measured = max(0.0, elapsed_ms)
                latencies.append(measured)
                sample_latencies.append(measured)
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
            sample_latencies.append(None)
            errors.append(
                {
                    "sample": sample_number,
                    "error": "; ".join(sample_errors) or "All resolved addresses failed",
                }
            )

    attempts = samples
    successes = len(latencies)
    loss_pct = round((attempts - successes) / attempts * 100, 2)
    jitter_ms = _adjacent_jitter(sample_latencies)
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
        "jitter_ms": jitter_ms,
        "errors": errors,
        "error": error_text,
    }



def _windows_icmp_echo(address: str, timeout: float) -> float:
    """Send one IPv4 Echo using Windows IP Helper (no raw-socket privilege needed)."""
    if os.name != "nt":
        raise OSError("Windows IP Helper ICMP API is unavailable on this platform")

    from ctypes import wintypes

    # ICMP_ECHO_REPLY contains native pointers. ctypes.c_void_p preserves the
    # current process ABI, including 64-bit Python on 64-bit Windows.
    class IpOptionInformation(ctypes.Structure):
        _fields_ = [
            ("Ttl", ctypes.c_ubyte),
            ("Tos", ctypes.c_ubyte),
            ("Flags", ctypes.c_ubyte),
            ("OptionsSize", ctypes.c_ubyte),
            ("OptionsData", ctypes.c_void_p),
        ]

    class IcmpEchoReply(ctypes.Structure):
        _fields_ = [
            ("Address", wintypes.ULONG),
            ("Status", wintypes.ULONG),
            ("RoundTripTime", wintypes.ULONG),
            ("DataSize", wintypes.USHORT),
            ("Reserved", wintypes.USHORT),
            ("Data", ctypes.c_void_p),
            ("Options", IpOptionInformation),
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
    reply_buffer = ctypes.create_string_buffer(ctypes.sizeof(IcmpEchoReply) + 128)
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
            ctypes.POINTER(IcmpEchoReply),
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
    """Measure true IPv4/IPv6 ICMP Echo RTT with platform-native tooling.

    Windows IPv4 uses the native IP Helper API. Other address families and
    platforms use the system ping executable, without a shell. Each sample
    fails over through resolver-returned addresses before counting packet loss.
    """
    if not host or not isinstance(host, str):
        raise ValueError("host must be a non-empty hostname")
    if not isinstance(samples, int) or isinstance(samples, bool) or not 1 <= samples <= 10:
        raise ValueError("samples must be between 1 and 10")
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("timeout must be finite and positive")

    candidates: list[str] = []
    for address in addresses or []:
        try:
            normalized = str(ipaddress.ip_address(str(address)))
        except ValueError:
            continue
        if normalized not in candidates:
            candidates.append(normalized)

    if not candidates:
        return {
            "status": "unknown",
            "transport": "icmp_echo",
            "host": host,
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
            "error": "No valid IPv4 or IPv6 address was resolved for ICMP Echo",
        }

    echo_sender = sender or _default_icmp_sender
    latencies: list[float] = []
    sample_latencies: list[float | None] = []
    successful_addresses: list[str] = []
    fallback_errors: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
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
            try:
                value = float(echo_sender(address, timeout))
                if not math.isfinite(value) or value < 0:
                    raise ValueError("ICMP sender returned an invalid RTT")
                measured = round(value, 3)
                latencies.append(measured)
                sample_latencies.append(measured)
                successful_addresses.append(address)
                sample_success = True
                break
            except (OSError, TimeoutError, ValueError, subprocess.SubprocessError) as exc:
                message = str(exc)[:300]
                sample_errors.append(f"{address}: {message}")
                fallback_errors.append(
                    {"sample": sample_number, "address": address, "error": message}
                )

        if not sample_success:
            sample_latencies.append(None)
            errors.append(
                {
                    "sample": sample_number,
                    "error": "; ".join(sample_errors) or "All resolved addresses failed",
                }
            )

    attempts = samples
    successes = len(latencies)
    most_used_address = (
        max(dict.fromkeys(successful_addresses), key=successful_addresses.count)
        if successful_addresses else None
    )
    return {
        "status": "up" if successes else "down",
        "transport": "icmp_echo",
        "host": host,
        "address": most_used_address,
        "addresses_tried": addresses_tried,
        "attempts": attempts,
        "successes": successes,
        "fallback_attempts": fallback_attempts,
        "fallback_errors": fallback_errors,
        "packet_loss_pct": round((attempts - successes) / attempts * 100, 2),
        "samples_ms": latencies,
        "min_ms": round(min(latencies), 2) if latencies else None,
        "avg_ms": round(mean(latencies), 2) if latencies else None,
        "median_ms": round(median(latencies), 2) if latencies else None,
        "max_ms": round(max(latencies), 2) if latencies else None,
        "jitter_ms": _adjacent_jitter(sample_latencies),
        "errors": errors,
        "error": "; ".join(item["error"] for item in errors[:2]) or None,
    }
