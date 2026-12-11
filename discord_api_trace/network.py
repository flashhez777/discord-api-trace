"""Direct TCP-connect and ICMP Echo latency measurements for Discord service edges.

TCP metrics time a local connection handshake to port 443. ICMP metrics time
network-layer Echo replies. Both are local-vantage measurements, not remote
or worldwide RTT from a single host.
"""

from __future__ import annotations

import ctypes
import errno
import ipaddress
import math
import os
import re
import selectors
import shutil
import socket
from .dns import resolve_address_info
import subprocess
import sys
import time
from statistics import mean, median
from typing import Any, Callable, Sequence




_PING_TIME_PATTERN = re.compile(
    r"\btime\s*([=<])\s*(\d+(?:[.,]\d+)?)\s*ms\b",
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

    output = "\n".join(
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



def _interleave_address_info(
    address_info: Sequence[tuple[Any, ...]],
) -> list[tuple[Any, ...]]:
    """Interleave IPv6 and IPv4 candidates while preserving resolver family preference."""
    ipv6: list[tuple[Any, ...]] = []
    ipv4: list[tuple[Any, ...]] = []
    seen: set[tuple[Any, ...]] = set()
    for item in address_info:
        if len(item) < 5 or item[0] not in (socket.AF_INET6, socket.AF_INET):
            continue
        key = (item[0], item[4])
        if key in seen:
            continue
        seen.add(key)
        (ipv6 if item[0] == socket.AF_INET6 else ipv4).append(item)
    first_family = next(
        (item[0] for item in address_info if item[0] in (socket.AF_INET6, socket.AF_INET)),
        socket.AF_INET6 if ipv6 else socket.AF_INET,
    )
    first, second = (ipv6, ipv4) if first_family == socket.AF_INET6 else (ipv4, ipv6)
    ordered: list[tuple[Any, ...]] = []
    for index in range(max(len(first), len(second))):
        if index < len(first):
            ordered.append(first[index])
        if index < len(second):
            ordered.append(second[index])
    return ordered


def probe_happy_eyeballs(
    host: str,
    *,
    port: int = 443,
    timeout: float = 3.0,
    attempt_delay: float = 0.25,
    resolver: Callable[..., Any] | None = None,
    socket_factory: Callable[..., Any] = socket.socket,
) -> dict[str, Any]:
    """Race interleaved IPv6/IPv4 TCP attempts with a bounded Happy Eyeballs v2 delay."""
    if not isinstance(host, str) or not host.strip() or any(ch.isspace() for ch in host) or "/" in host:
        raise ValueError("host must be a hostname, not a URL or path")
    if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
        raise ValueError("port must be between 1 and 65535")
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("timeout must be finite and positive")
    if not math.isfinite(attempt_delay) or not 0.01 <= attempt_delay <= 2.0:
        raise ValueError("attempt_delay must be between 0.01 and 2 seconds")

    resolved, dns_ms, dns_error, dns_attempts = resolve_address_info(
        host,
        port,
        socktype=socket.SOCK_STREAM,
        resolver=resolver,
    )
    if dns_error is not None:
        return {
            "status": "down", "transport": "happy_eyeballs_tcp",
            "host": host, "port": port, "family": None, "address": None,
            "dns_ms": dns_ms, "dns_attempts": dns_attempts,
            "rtt_ms": None, "attempts": 0, "addresses": [],
            "attempt_delay_ms": round(attempt_delay * 1000, 1),
            "error_type": type(dns_error).__name__,
            "error": (
                f"DNS name resolution failed after {dns_attempts} attempt(s): "
                f"{str(dns_error)[:200]}. Check the system DNS server and VPN/corporate DNS routing."
            ),
        }
    candidates = _interleave_address_info(resolved)
    if not candidates:
        return {
            "status": "unknown", "transport": "happy_eyeballs_tcp",
            "host": host, "port": port, "family": None, "address": None,
            "dns_ms": dns_ms, "rtt_ms": None, "attempts": 0, "addresses": [],
            "attempt_delay_ms": round(attempt_delay * 1000, 1),
            "error": "The resolver returned no IPv4 or IPv6 stream addresses",
        }

    pending_codes = {
        0,
        errno.EINPROGRESS,
        errno.EWOULDBLOCK,
        errno.EALREADY,
        errno.EINTR,
        getattr(errno, "WSAEWOULDBLOCK", 10035),
        getattr(errno, "WSAEINPROGRESS", 10036),
    }
    selector = selectors.DefaultSelector()
    pending: dict[Any, tuple[tuple[Any, ...], dict[str, Any]]] = {}
    attempt_records: list[dict[str, Any]] = []
    winner: dict[str, Any] | None = None
    connect_started = time.perf_counter()
    deadline = connect_started + timeout
    next_launch_at = connect_started
    next_index = 0

    def close_pending() -> None:
        for active_socket in list(pending):
            try:
                selector.unregister(active_socket)
            except (KeyError, ValueError, OSError):
                pass
            try:
                active_socket.close()
            except OSError:
                pass
            pending.pop(active_socket, None)

    try:
        while time.perf_counter() < deadline:
            now = time.perf_counter()
            should_launch = next_index < len(candidates) and (
                not pending or now >= next_launch_at
            )
            if should_launch:
                candidate = candidates[next_index]
                next_index += 1
                family, socktype, protocol, _canonical_name, sockaddr = candidate
                address = str(sockaddr[0])
                record: dict[str, Any] = {
                    "family": "IPv6" if family == socket.AF_INET6 else "IPv4",
                    "address": address,
                    "started_ms": round((now - connect_started) * 1000, 2),
                }
                attempt_records.append(record)
                active_socket: Any = None
                try:
                    active_socket = socket_factory(family, socktype, protocol)
                    active_socket.setblocking(False)
                    error_code = active_socket.connect_ex(sockaddr)
                    if error_code == 0 or error_code == getattr(errno, "EISCONN", 106):
                        winner = {
                            "family": record["family"],
                            "address": address,
                            "rtt_ms": round((time.perf_counter() - connect_started) * 1000, 2),
                        }
                        active_socket.close()
                        break
                    if error_code not in pending_codes:
                        record["error"] = f"socket error {error_code}"
                        active_socket.close()
                        active_socket = None
                        next_launch_at = time.perf_counter()
                    else:
                        selector.register(active_socket, selectors.EVENT_WRITE)
                        pending[active_socket] = (candidate, record)
                        next_launch_at = time.perf_counter() + attempt_delay
                except OSError as exc:
                    record["error"] = f"{type(exc).__name__}: {str(exc)[:160]}"
                    if active_socket is not None:
                        try:
                            active_socket.close()
                        except OSError:
                            pass
                    next_launch_at = time.perf_counter()
                continue

            if not pending and next_index >= len(candidates):
                break

            wait_until = deadline
            if next_index < len(candidates):
                wait_until = min(wait_until, next_launch_at)
            wait_for = max(0.0, wait_until - time.perf_counter())
            events = selector.select(wait_for)
            for key, _mask in events:
                active_socket = key.fileobj
                candidate, record = pending.pop(active_socket)
                try:
                    selector.unregister(active_socket)
                except (KeyError, ValueError, OSError):
                    pass
                try:
                    error_code = active_socket.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
                except OSError as exc:
                    error_code = getattr(exc, "errno", None) or 1
                if error_code == 0:
                    family, _socktype, _protocol, _canonical_name, sockaddr = candidate
                    winner = {
                        "family": "IPv6" if family == socket.AF_INET6 else "IPv4",
                        "address": str(sockaddr[0]),
                        "rtt_ms": round((time.perf_counter() - connect_started) * 1000, 2),
                    }
                    try:
                        active_socket.close()
                    except OSError:
                        pass
                    break
                record["error"] = f"socket error {error_code}"
                try:
                    active_socket.close()
                except OSError:
                    pass
                next_launch_at = time.perf_counter()
            if winner is not None:
                break
    finally:
        close_pending()
        selector.close()

    addresses = [
        {"family": "IPv6" if item[0] == socket.AF_INET6 else "IPv4", "address": str(item[4][0])}
        for item in candidates
    ]
    common = {
        "transport": "happy_eyeballs_tcp",
        "host": host,
        "port": port,
        "dns_ms": dns_ms,
        "dns_attempts": dns_attempts,
        "attempts": len(attempt_records),
        "attempt_delay_ms": round(attempt_delay * 1000, 1),
        "addresses": addresses,
        "attempt_history": attempt_records,
    }
    if winner is None:
        errors = [item.get("error") for item in attempt_records if item.get("error")]
        return {
            "status": "down", **common,
            "family": None, "address": None, "rtt_ms": None,
            "error": "; ".join(errors[:3]) or "No address completed a TCP connection before the timeout",
        }
    return {
        "status": "up", **common,
        **winner,
        "connection_attempt_delay_ms": round(attempt_delay * 1000, 1),
    }


_ROUTE_RTT_PATTERN = re.compile(
    r"(?<![\w.])(<)?(\d+(?:[.,]\d+)?)\s*ms\b",
    re.IGNORECASE,
)


def _parse_route_output(
    output: str, *, max_hops: int,
) -> tuple[list[dict[str, Any]], int | None]:
    """Extract hop addresses, RTTs, timeout markers and path-MTU hints.

    tracepath may emit a PMTU-only record and then a response record for
    the same hop. Merge these records rather than counting them separately.
    """
    parsed_hops: dict[int, dict[str, Any]] = {}
    for line in (output or "").splitlines():
        match = re.match(r"^\s*(\d+)\??:?\s+(.*)$", line)
        if not match:
            continue
        number = int(match.group(1))
        if not 1 <= number <= max_hops:
            continue
        tail = match.group(2)
        hop = parsed_hops.setdefault(number, {
            "hop": number,
            "address": None,
            "rtt_samples_ms": [],
            "avg_rtt_ms": None,
            "status": "timeout",
        })
        addresses: list[str] = []
        for token in re.findall(r"[0-9A-Fa-f:.%]+", tail):
            if "." not in token and ":" not in token:
                continue
            try:
                parsed = ipaddress.ip_address(token.split("%", 1)[0])
            except ValueError:
                continue
            normalized = str(parsed)
            if normalized not in addresses:
                addresses.append(normalized)
        if hop["address"] is None and addresses:
            hop["address"] = addresses[0]
        samples: list[float] = []
        for less_than, raw_value in _ROUTE_RTT_PATTERN.findall(tail):
            value = float(raw_value.replace(",", "."))
            samples.append(round(value / 2.0 if less_than else value, 3))
        hop["rtt_samples_ms"].extend(samples)
        all_samples = hop["rtt_samples_ms"]
        hop["avg_rtt_ms"] = round(mean(all_samples), 3) if all_samples else None
        if hop["address"] is not None or all_samples:
            hop["status"] = "replied"
    mtu_matches = re.findall(r"\bpmtu\s+(\d+)\b", output or "", re.IGNORECASE)
    hops = [parsed_hops[number] for number in sorted(parsed_hops)]
    return hops, int(mtu_matches[-1]) if mtu_matches else None

def probe_route_trace(
    host: str,
    *,
    timeout: float = 1.0,
    max_hops: int = 8,
    platform_name: str | None = None,
    runner: Callable[..., Any] | None = None,
    which: Callable[[str], str | None] | None = None,
) -> dict[str, Any]:
    """Run a bounded OS-native route trace without raw sockets or shell execution."""
    if (
        not isinstance(host, str) or not host.strip()
        or any(ch.isspace() for ch in host) or any(ch in host for ch in "/?#")
    ):
        raise ValueError("host must be a hostname or IP address, not a URL")
    if not math.isfinite(timeout) or not 0.2 <= timeout <= 30:
        raise ValueError("timeout must be between 0.2 and 30 seconds")
    if not isinstance(max_hops, int) or isinstance(max_hops, bool) or not 1 <= max_hops <= 30:
        raise ValueError("max_hops must be between 1 and 30")

    platform_name = platform_name or ("win32" if os.name == "nt" else sys.platform)
    find_executable = which or shutil.which
    timeout_per_hop = min(timeout, 0.5)
    wait_ms = max(100, int(timeout_per_hop * 1000))
    if platform_name.startswith("win"):
        executable = find_executable("tracert") or find_executable("tracert.exe")
        if not executable:
            return {
                "status": "unavailable", "transport": "icmp_traceroute",
                "host": host, "reason": "Windows tracert is not available on this system",
            }
        command = [executable, "-d", "-h", str(max_hops), "-w", str(wait_ms), host]
        transport = "icmp_traceroute"
        process_timeout = max(4.0, min(30.0, max_hops * timeout_per_hop * 3 + 2))
    else:
        executable = find_executable("traceroute")
        if executable:
            command = [
                executable, "-n", "-m", str(max_hops), "-q", "1",
                "-w", f"{timeout_per_hop:.2f}", host,
            ]
            transport = "udp_traceroute"
            process_timeout = max(4.0, min(30.0, max_hops * timeout_per_hop + 2))
        else:
            executable = find_executable("tracepath")
            if not executable:
                return {
                    "status": "unavailable", "transport": "udp_traceroute",
                    "host": host,
                    "reason": "Neither traceroute nor tracepath is installed on this system",
                }
            command = [executable, "-n", "-m", str(max_hops), host]
            transport = "udp_tracepath"
            process_timeout = max(4.0, min(30.0, max_hops * timeout_per_hop + 2))

    environment = os.environ.copy()
    environment["LC_ALL"] = "C"
    environment["LANG"] = "C"
    kwargs: dict[str, Any] = {
        "capture_output": True, "text": True, "encoding": "utf-8",
        "errors": "replace", "timeout": process_timeout, "check": False,
        "shell": False, "env": environment,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        completed = (runner or subprocess.run)(command, **kwargs)
    except subprocess.TimeoutExpired:
        return {
            "status": "degraded", "transport": transport, "host": host,
            "max_hops": max_hops, "error": "Native route trace exceeded its bounded process timeout",
        }
    except OSError as exc:
        return {
            "status": "down", "transport": transport, "host": host,
            "error_type": type(exc).__name__, "error": str(exc)[:240],
        }

    output = "\n".join(
        part for part in (getattr(completed, "stdout", ""), getattr(completed, "stderr", ""))
        if part
    )
    hops, path_mtu = _parse_route_output(output, max_hops=max_hops)
    responded = sum(item["status"] == "replied" for item in hops)
    status = "up" if hops and responded == len(hops) and completed.returncode == 0 else (
        "degraded" if responded else "down"
    )
    return {
        "status": status, "transport": transport, "host": host,
        "max_hops": max_hops, "hop_count": len(hops),
        "responding_hops": responded, "path_mtu_bytes": path_mtu,
        "hops": hops[:max_hops], "process_exit_code": int(completed.returncode),
        "error": None if hops else (" ".join(output.split())[:240] or "No route hops were reported"),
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
