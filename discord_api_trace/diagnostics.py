"""Layered, opt-in network diagnostics for Discord service connectivity.

All probes are bounded, read-only client requests. Direct TCP/TLS/UDP probes bypass
HTTP proxy settings; HTTP(S) probes honour the user's normal HTTPX environment.
"""
from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import secrets
import socket
import ssl
import statistics
import struct
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Callable
from urllib.parse import urlsplit

import httpx

from .network import (
    probe_happy_eyeballs, probe_icmp_echo, probe_route_trace, probe_tcp_connect,
)
from .dns import is_dns_resolution_error, resolve_address_info
from .tls import (
    configure_aioquic_trust,
    create_verified_ssl_context,
    is_certificate_verification_error,
)

DNS_RESOLVERS = (
    {"name": "Cloudflare", "ip": "1.1.1.1", "tls_name": "one.one.one.one"},
    {"name": "Google", "ip": "8.8.8.8", "tls_name": "dns.google"},
)
DOH_RESOLVERS = (
    {"name": "Cloudflare DoH", "url": "https://cloudflare-dns.com/dns-query"},
    {"name": "Google DoH", "url": "https://dns.google/resolve"},
)
STUN_SERVERS = (
    ("Cloudflare STUN", "stun.cloudflare.com", 3478),
    ("Google STUN", "stun.l.google.com", 19302),
)
DNS_TYPES = {"A": 1, "AAAA": 28, "SVCB": 64, "HTTPS": 65}
DNS_TYPE_NAMES = {value: key for key, value in DNS_TYPES.items()}
DNS_RCODE_NAMES = {
    0: "NOERROR", 1: "FORMERR", 2: "SERVFAIL", 3: "NXDOMAIN",
    4: "NOTIMP", 5: "REFUSED",
}
STUN_COOKIE = 0x2112A442


def _encode_qname(name: str) -> bytes:
    if not isinstance(name, str) or not name.strip():
        raise ValueError("DNS name must be a non-empty hostname")
    normalized = name.rstrip(".")
    if len(normalized) > 253:
        raise ValueError("DNS name is too long")
    labels = normalized.encode("idna").split(b".")
    if any(not label or len(label) > 63 for label in labels):
        raise ValueError("DNS name contains an invalid label")
    return b"".join(bytes((len(label),)) + label for label in labels) + b"\x00"


def build_dns_query(name: str, record_type: str = "A", *, dnssec_ok: bool = True) -> tuple[bytes, int]:
    """Build a bounded EDNS(0) recursive query, optionally setting the DO bit."""
    qtype = DNS_TYPES.get(record_type.upper()) if isinstance(record_type, str) else None
    if qtype is None:
        raise ValueError("record_type must be A, AAAA, SVCB, or HTTPS")
    transaction_id = int.from_bytes(secrets.token_bytes(2), "big")
    header = struct.pack("!HHHHHH", transaction_id, 0x0100, 1, 0, 0, 1)
    question = _encode_qname(name) + struct.pack("!HH", qtype, 1)
    edns_flags = 0x8000 if dnssec_ok else 0
    opt = b"\x00" + struct.pack("!HHIH", 41, 1232, edns_flags, 0)
    return header + question + opt, transaction_id


def _decode_dns_name(packet: bytes, offset: int) -> tuple[str, int]:
    labels: list[str] = []
    cursor = offset
    end_offset: int | None = None
    visited: set[int] = set()
    for _ in range(128):
        if cursor >= len(packet):
            raise ValueError("DNS name extends beyond response")
        length = packet[cursor]
        if length & 0xC0 == 0xC0:
            if cursor + 1 >= len(packet):
                raise ValueError("Truncated DNS compression pointer")
            pointer = ((length & 0x3F) << 8) | packet[cursor + 1]
            if pointer in visited or pointer >= len(packet):
                raise ValueError("Invalid DNS compression pointer")
            visited.add(pointer)
            if end_offset is None:
                end_offset = cursor + 2
            cursor = pointer
            continue
        if length & 0xC0:
            raise ValueError("Unsupported DNS label encoding")
        cursor += 1
        if length == 0:
            return ".".join(labels), end_offset if end_offset is not None else cursor
        if length > 63 or cursor + length > len(packet):
            raise ValueError("Invalid DNS label length")
        labels.append(packet[cursor:cursor + length].decode("ascii", "replace"))
        cursor += length
    raise ValueError("DNS name pointer loop or excessive labels")


def _parse_svcb_rdata(packet: bytes, start: int, end: int) -> dict[str, Any]:
    """Decode SVCB/HTTPS priority, target and standardized service parameters."""
    if start + 3 > end:
        raise ValueError("SVCB/HTTPS RDATA is truncated")
    priority = struct.unpack("!H", packet[start:start + 2])[0]
    target_name, cursor = _decode_dns_name(packet, start + 2)
    if cursor > end:
        raise ValueError("SVCB/HTTPS target name exceeds its record")
    key_names = {
        0: "mandatory", 1: "alpn", 2: "no-default-alpn", 3: "port",
        4: "ipv4hint", 5: "ech", 6: "ipv6hint", 7: "dohpath",
        8: "ohttp",
    }
    parameters: list[dict[str, Any]] = []
    previous_key = -1
    while cursor < end:
        if cursor + 4 > end:
            raise ValueError("SVCB/HTTPS service parameter header is truncated")
        key, length = struct.unpack("!HH", packet[cursor:cursor + 4])
        cursor += 4
        value_end = cursor + length
        if value_end > end:
            raise ValueError("SVCB/HTTPS service parameter value is truncated")
        if key <= previous_key:
            raise ValueError("SVCB/HTTPS service parameter keys are duplicated or unordered")
        previous_key = key
        raw = packet[cursor:value_end]
        parsed: dict[str, Any] = {
            "key": key, "name": key_names.get(key, f"key{key}"), "length": length,
        }
        if key == 0:
            if length % 2:
                raise ValueError("SVCB mandatory parameter has an invalid length")
            parsed["mandatory"] = [
                struct.unpack("!H", raw[index:index + 2])[0]
                for index in range(0, length, 2)
            ]
        elif key == 1:
            alpn: list[str] = []
            offset = 0
            while offset < length:
                size = raw[offset]
                offset += 1
                if size == 0 or offset + size > length:
                    raise ValueError("SVCB ALPN parameter is malformed")
                alpn.append(raw[offset:offset + size].decode("ascii", "replace"))
                offset += size
            parsed["alpn"] = alpn
        elif key == 3:
            if length != 2:
                raise ValueError("SVCB port parameter must be two bytes")
            parsed["port"] = struct.unpack("!H", raw)[0]
        elif key == 4:
            if length % 4:
                raise ValueError("SVCB IPv4 hint parameter has an invalid length")
            parsed["ipv4hint"] = [
                socket.inet_ntop(socket.AF_INET, raw[index:index + 4])
                for index in range(0, length, 4)
            ]
        elif key == 5:
            parsed["ech_config_present"] = bool(length)
        elif key == 6:
            if length % 16:
                raise ValueError("SVCB IPv6 hint parameter has an invalid length")
            parsed["ipv6hint"] = [
                socket.inet_ntop(socket.AF_INET6, raw[index:index + 16])
                for index in range(0, length, 16)
            ]
        elif key == 7:
            parsed["dohpath"] = raw.decode("utf-8", "replace")
        parameters.append(parsed)
        cursor = value_end
    return {
        "priority": priority,
        "target_name": target_name or ".",
        "parameters": parameters,
        "ech_config_present": any(item["key"] == 5 and item["length"] > 0 for item in parameters),
    }


def parse_dns_response(packet: bytes, transaction_id: int) -> dict[str, Any]:
    """Validate a DNS response and decode common address answers and DNSSEC AD."""
    if len(packet) < 12:
        raise ValueError("DNS response header is truncated")
    response_id, flags, questions, answers, authorities, additional = struct.unpack("!HHHHHH", packet[:12])
    if response_id != transaction_id:
        raise ValueError("DNS transaction ID does not match")
    if not flags & 0x8000:
        raise ValueError("DNS packet is not a response")
    if flags & 0x0200:
        raise ValueError("DNS response was truncated; retry over TCP")
    cursor = 12
    for _ in range(questions):
        _name, cursor = _decode_dns_name(packet, cursor)
        if cursor + 4 > len(packet):
            raise ValueError("DNS question is truncated")
        cursor += 4
    decoded: list[dict[str, Any]] = []
    for _ in range(answers):
        owner, cursor = _decode_dns_name(packet, cursor)
        if cursor + 10 > len(packet):
            raise ValueError("DNS answer header is truncated")
        rtype, rclass, ttl, rdlength = struct.unpack("!HHIH", packet[cursor:cursor + 10])
        cursor += 10
        end = cursor + rdlength
        if end > len(packet):
            raise ValueError("DNS answer data is truncated")
        value: str | None = None
        if rtype == 1 and rdlength == 4:
            value = socket.inet_ntop(socket.AF_INET, packet[cursor:end])
        elif rtype == 28 and rdlength == 16:
            value = socket.inet_ntop(socket.AF_INET6, packet[cursor:end])
        elif rtype == 5:
            value, _ = _decode_dns_name(packet, cursor)
        answer: dict[str, Any] = {
            "name": owner, "type": DNS_TYPE_NAMES.get(rtype, str(rtype)),
            "class": rclass, "ttl": ttl, "value": value,
        }
        if rtype in (64, 65):
            answer["service_binding"] = _parse_svcb_rdata(packet, cursor, end)
        decoded.append(answer)
        cursor = end
    return {
        "rcode": flags & 0x000F,
        "rcode_name": DNS_RCODE_NAMES.get(flags & 0x000F, f"RCODE_{flags & 0x000F}"),
        "authenticated_data": bool(flags & 0x0020),
        "recursion_available": bool(flags & 0x0080),
        "answer_count": answers,
        "authority_count": authorities,
        "additional_count": additional,
        "answers": decoded[:16],
    }


def _socket_family(address: str) -> int:
    return socket.AF_INET6 if ipaddress.ip_address(address).version == 6 else socket.AF_INET


def _recv_exact(sock: Any, length: int) -> bytes:
    chunks = bytearray()
    while len(chunks) < length:
        block = sock.recv(length - len(chunks))
        if not block:
            raise OSError("Connection closed before the DNS response was complete")
        chunks.extend(block)
    return bytes(chunks)


def probe_dns_server(
    server: str, name: str, *, transport: str = "udp", record_type: str = "A",
    timeout: float = 3.0, socket_factory: Callable[..., Any] = socket.socket,
) -> dict[str, Any]:
    """Measure a DNS wire-format exchange over classic UDP or TCP port 53."""
    query, transaction_id = build_dns_query(name, record_type)
    family = _socket_family(server)
    sock_type = socket.SOCK_DGRAM if transport == "udp" else socket.SOCK_STREAM
    started = time.perf_counter()
    with socket_factory(family, sock_type) as sock:
        sock.settimeout(timeout)
        sock.connect((server, 53))
        if transport == "udp":
            sock.send(query)
            response = sock.recv(4096)
        elif transport == "tcp":
            sock.sendall(struct.pack("!H", len(query)) + query)
            length = struct.unpack("!H", _recv_exact(sock, 2))[0]
            if not 12 <= length <= 65535:
                raise ValueError("DNS-over-TCP response length is invalid")
            response = _recv_exact(sock, length)
        else:
            raise ValueError("DNS transport must be udp or tcp")
    elapsed = round((time.perf_counter() - started) * 1000, 2)
    decoded = parse_dns_response(response, transaction_id)
    return {
        "status": "up", "transport": f"dns_{transport}", "server": server,
        "port": 53, "query": name, "record_type": record_type.upper(),
        "rtt_ms": elapsed, **decoded,
    }


def probe_dns_over_tls(
    server: str, server_name: str, name: str, *, record_type: str = "A", timeout: float = 3.0,
    connector: Callable[..., Any] = socket.create_connection,
    context_factory: Callable[[], ssl.SSLContext] | None = None,
) -> dict[str, Any]:
    """Send one length-prefixed DNS query over verified DNS-over-TLS (RFC 7858)."""
    query, transaction_id = build_dns_query(name, record_type)
    started = time.perf_counter()
    raw = connector((server, 853), timeout=timeout)
    tcp_ms = round((time.perf_counter() - started) * 1000, 2)
    context = (context_factory or create_verified_ssl_context)()
    context.set_alpn_protocols(["dot"])
    tls_started = time.perf_counter()
    with context.wrap_socket(raw, server_hostname=server_name) as secure:
        tls_ms = round((time.perf_counter() - tls_started) * 1000, 2)
        secure.settimeout(timeout)
        request_started = time.perf_counter()
        secure.sendall(struct.pack("!H", len(query)) + query)
        length = struct.unpack("!H", _recv_exact(secure, 2))[0]
        if not 12 <= length <= 65535:
            raise ValueError("DNS-over-TLS response length is invalid")
        response = _recv_exact(secure, length)
        query_ms = round((time.perf_counter() - request_started) * 1000, 2)
        tls_version = secure.version()
        cipher = secure.cipher()
    decoded = parse_dns_response(response, transaction_id)
    return {
        "status": "up", "transport": "dns_over_tls", "server": server,
        "server_name": server_name, "port": 853, "tcp_ms": tcp_ms,
        "tls_handshake_ms": tls_ms, "query_rtt_ms": query_ms,
        "tls_version": tls_version, "cipher": cipher[0] if cipher else None,
        **decoded,
    }


def probe_dns_over_https(
    endpoint: str, provider: str, name: str, *, record_type: str = "A", timeout: float = 3.0,
    client_factory: Callable[..., Any] = httpx.Client,
) -> dict[str, Any]:
    """Measure a DNS-over-HTTPS JSON query using verified HTTPX TLS."""
    parsed = urlsplit(endpoint)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError("DoH endpoint must be an HTTPS URL")
    started = time.perf_counter()
    with client_factory(
        timeout=httpx.Timeout(timeout),
        http2=True,
        trust_env=True,
        verify=create_verified_ssl_context(),
    ) as client:
        response = client.get(
            endpoint, params={"name": name, "type": DNS_TYPES[record_type.upper()]},
            headers={"Accept": "application/dns-json"},
        )
        response.raise_for_status()
        payload = response.json()
    elapsed = round((time.perf_counter() - started) * 1000, 2)
    answers = payload.get("Answer") or []
    return {
        "status": "up", "transport": "dns_over_https", "provider": provider,
        "endpoint": endpoint, "rtt_ms": elapsed, "http_version": response.http_version,
        "http_status": response.status_code, "rcode": payload.get("Status"),
        "dnssec_ad": payload.get("AD"), "answer_count": len(answers),
        "answers": answers[:16],
    }


def _build_stun_request(transaction_id: bytes | None = None) -> tuple[bytes, bytes]:
    transaction_id = transaction_id or secrets.token_bytes(12)
    if len(transaction_id) != 12:
        raise ValueError("STUN transaction ID must contain 12 bytes")
    return struct.pack("!HHI12s", 0x0001, 0, STUN_COOKIE, transaction_id), transaction_id


def parse_stun_response(packet: bytes, transaction_id: bytes) -> dict[str, Any]:
    """Validate RFC 5389/8489 Binding Success and decode XOR-MAPPED-ADDRESS."""
    if len(packet) < 20:
        raise ValueError("STUN response header is truncated")
    message_type, message_length, cookie, response_id = struct.unpack("!HHI12s", packet[:20])
    if message_type != 0x0101 or cookie != STUN_COOKIE or response_id != transaction_id:
        raise ValueError("STUN response type, magic cookie, or transaction ID is invalid")
    if message_length % 4 or 20 + message_length > len(packet):
        raise ValueError("STUN attribute length is invalid")
    cursor, end = 20, 20 + message_length
    mapped: str | None = None
    mapped_port: int | None = None
    while cursor + 4 <= end:
        attr_type, attr_length = struct.unpack("!HH", packet[cursor:cursor + 4])
        cursor += 4
        if cursor + attr_length > end:
            raise ValueError("STUN attribute is truncated")
        value = packet[cursor:cursor + attr_length]
        if attr_type == 0x0020 and attr_length >= 8:
            family = value[1]
            mapped_port = struct.unpack("!H", value[2:4])[0] ^ (STUN_COOKIE >> 16)
            if family == 1 and attr_length == 8:
                mask = struct.pack("!I", STUN_COOKIE)
                address = bytes(a ^ b for a, b in zip(value[4:8], mask))
                mapped = socket.inet_ntop(socket.AF_INET, address)
            elif family == 2 and attr_length == 20:
                mask = struct.pack("!I", STUN_COOKIE) + transaction_id
                address = bytes(a ^ b for a, b in zip(value[4:20], mask))
                mapped = socket.inet_ntop(socket.AF_INET6, address)
        elif attr_type == 0x0001 and attr_length >= 8 and mapped is None:
            family = value[1]
            mapped_port = struct.unpack("!H", value[2:4])[0]
            if family == 1 and attr_length == 8:
                mapped = socket.inet_ntop(socket.AF_INET, value[4:8])
            elif family == 2 and attr_length == 20:
                mapped = socket.inet_ntop(socket.AF_INET6, value[4:20])
        cursor += attr_length + ((4 - attr_length % 4) % 4)
    if mapped is None or mapped_port is None:
        raise ValueError("STUN response did not contain a supported mapped address")
    return {"mapped_address": mapped, "mapped_port": mapped_port}


def probe_stun(
    host: str, port: int, *, timeout: float = 3.0, samples: int = 3,
    socket_factory: Callable[..., Any] = socket.socket,
) -> dict[str, Any]:
    """Measure UDP request/response RTT and NAT-mapped endpoint with STUN Binding."""
    addresses, dns_ms, dns_error, dns_attempts = resolve_address_info(
        host,
        port,
        socktype=socket.SOCK_DGRAM,
    )
    if dns_error is not None:
        raise dns_error
    candidates = list(dict.fromkeys((item[0], item[4][0]) for item in addresses))
    if not candidates:
        raise OSError("STUN hostname did not resolve")
    timings: list[float] = []
    mapped: dict[str, Any] | None = None
    errors: list[str] = []
    for _ in range(samples):
        sample_ok = False
        for family, address in candidates:
            request, transaction_id = _build_stun_request()
            started = time.perf_counter()
            try:
                with socket_factory(family, socket.SOCK_DGRAM) as sock:
                    sock.settimeout(timeout)
                    sock.connect((address, port))
                    sock.send(request)
                    response = sock.recv(2048)
                parsed = parse_stun_response(response, transaction_id)
                timings.append(round((time.perf_counter() - started) * 1000, 2))
                mapped = parsed
                sample_ok = True
                break
            except (OSError, TimeoutError, ValueError) as exc:
                errors.append(type(exc).__name__)
        if not sample_ok:
            timings.append(float("nan"))
    successful = [value for value in timings if value == value]
    return {
        "status": "up" if successful else "down", "transport": "stun_udp",
        "server": host, "port": port, "samples_ms": successful,
        "dns_ms": dns_ms, "dns_attempts": dns_attempts,
        "attempts": samples, "successes": len(successful),
        "packet_loss_pct": round((samples - len(successful)) / samples * 100, 2),
        "min_ms": min(successful) if successful else None,
        "avg_ms": round(statistics.mean(successful), 2) if successful else None,
        "median_ms": round(statistics.median(successful), 2) if successful else None,
        "max_ms": max(successful) if successful else None,
        "jitter_ms": round(statistics.mean(
            abs(b - a) for a, b in zip(successful, successful[1:])
        ), 2) if len(successful) > 1 else (0.0 if successful else None),
        "mapped_endpoint": mapped,
        "errors": errors[:3],
    }


def probe_tls_handshake(host: str, *, port: int = 443, timeout: float = 3.0) -> dict[str, Any]:
    """Measure direct TCP and verified TLS handshake time, plus negotiated metadata."""
    context = create_verified_ssl_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.set_alpn_protocols(["h2", "http/1.1"])
    started = time.perf_counter()
    raw = socket.create_connection((host, port), timeout=timeout)
    tcp_ms = round((time.perf_counter() - started) * 1000, 2)
    tls_started = time.perf_counter()
    with context.wrap_socket(raw, server_hostname=host) as secure:
        tls_ms = round((time.perf_counter() - tls_started) * 1000, 2)
        certificate = secure.getpeercert()
        cert_der = secure.getpeercert(binary_form=True)
        not_after = certificate.get("notAfter")
        expiry = (
            datetime.fromtimestamp(ssl.cert_time_to_seconds(not_after), timezone.utc).isoformat()
            if not_after else None
        )
        return {
            "status": "up", "transport": "tls_over_tcp", "host": host, "port": port,
            "tcp_connect_ms": tcp_ms, "tls_handshake_ms": tls_ms,
            "total_ms": round((time.perf_counter() - started) * 1000, 2),
            "tls_version": secure.version(), "cipher": secure.cipher()[0] if secure.cipher() else None,
            "alpn": secure.selected_alpn_protocol(), "certificate_expires_at": expiry,
            "certificate_sha256": hashlib.sha256(cert_der).hexdigest() if cert_der else None,
            "verification": "system trust store; hostname verification enabled",
        }


def probe_http(host: str, *, http2: bool, timeout: float = 3.0) -> dict[str, Any]:
    """Measure an HTTPS GET and report the negotiated HTTP version and response RTT."""
    path = "/api/v10/gateway" if host.lower() == "discord.com" else "/"
    url = f"https://{host}{path}"
    started = time.perf_counter()
    with httpx.Client(
        timeout=httpx.Timeout(timeout),
        http2=http2,
        trust_env=True,
        follow_redirects=True,
        verify=create_verified_ssl_context(),
        headers={"User-Agent": "Discord API Trace network diagnostics"},
    ) as client:
        response = client.get(url)
        elapsed = round((time.perf_counter() - started) * 1000, 2)
        return {
            "status": "up" if response.status_code < 500 else "degraded",
            "transport": "https", "host": host, "requested_http": "2" if http2 else "1.1",
            "http_version": response.http_version, "http_status": response.status_code,
            "rtt_ms": elapsed, "content_bytes": len(response.content),
            "tls": _httpx_tls_metadata(response),
        }


def _httpx_tls_metadata(response: httpx.Response) -> dict[str, Any]:
    try:
        stream = response.extensions.get("network_stream")
        ssl_object = stream.get_extra_info("ssl_object") if stream else None
        if ssl_object is None:
            return {}
        cipher = ssl_object.cipher()
        return {
            "version": ssl_object.version(),
            "cipher": cipher[0] if cipher else None,
            "alpn": ssl_object.selected_alpn_protocol(),
        }
    except (AttributeError, OSError, ssl.SSLError):
        return {}


def probe_gateway_websocket(*, timeout: float = 3.0) -> dict[str, Any]:
    """Measure Discord Gateway WSS upgrade, Hello, and application Ping/Pong RTT."""
    from websockets.sync.client import connect

    uri = "wss://gateway.discord.gg/?v=10&encoding=json"
    started = time.perf_counter()
    with connect(
        uri,
        open_timeout=timeout,
        close_timeout=1,
        max_size=65536,
        ssl=create_verified_ssl_context(),
        proxy=True,
    ) as websocket:
        connected_ms = round((time.perf_counter() - started) * 1000, 2)
        hello_started = time.perf_counter()
        message = websocket.recv(timeout=timeout)
        hello_wait_ms = round((time.perf_counter() - hello_started) * 1000, 2)
        hello = json.loads(message)
        if not isinstance(hello, dict) or hello.get("op") != 10:
            raise ValueError("Gateway did not send the expected Hello (opcode 10)")
        ping_started = time.perf_counter()
        pong_waiter = websocket.ping()
        if not pong_waiter.wait(timeout):
            raise TimeoutError("Gateway WebSocket Ping/Pong timed out")
        ping_ms = round((time.perf_counter() - ping_started) * 1000, 2)
        return {
            "status": "up", "transport": "wss", "host": "gateway.discord.gg",
            "connect_ms": connected_ms, "hello_wait_ms": hello_wait_ms,
            "ping_rtt_ms": ping_ms, "heartbeat_interval_ms": hello.get("d", {}).get("heartbeat_interval"),
        }


def build_doq_query(name: str, record_type: str = "A") -> bytes:
    """Build the two-byte length-prefixed DNS message required by RFC 9250.

    DNS transaction IDs are zero in DNS-over-QUIC.
    """
    query, _transaction_id = build_dns_query(name, record_type)
    query = b"\x00\x00" + query[2:]
    return struct.pack("!H", len(query)) + query


def probe_dns_over_quic(
    name: str, *, server: str = "9.9.9.9", port: int = 853,
    server_name: str = "dns.quad9.net", record_type: str = "A", timeout: float = 3.0,
) -> dict[str, Any]:
    """Measure DNS-over-QUIC handshake and DNS query RTT (RFC 9250)."""
    try:
        from aioquic.asyncio.client import connect
        from aioquic.asyncio.protocol import QuicConnectionProtocol
        from aioquic.quic.configuration import QuicConfiguration
        from aioquic.quic.events import StreamDataReceived
    except ImportError as exc:
        return {
            "status": "unavailable", "transport": "dns_over_quic",
            "reason": "Install QUIC support with: pip install discord-api-trace[quic]",
            "error_type": type(exc).__name__,
        }

    class DnsOverQuicProtocol(QuicConnectionProtocol):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self._dns_waiters: dict[int, tuple[asyncio.Future[bytes], bytearray]] = {}

        async def query(self, payload: bytes, query_timeout: float) -> bytes:
            stream_id = self._quic.get_next_available_stream_id()
            waiter: asyncio.Future[bytes] = asyncio.get_running_loop().create_future()
            self._dns_waiters[stream_id] = (waiter, bytearray())
            self._quic.send_stream_data(
                stream_id,
                struct.pack("!H", len(payload)) + payload,
                end_stream=True,
            )
            self.transmit()
            try:
                return await asyncio.wait_for(waiter, timeout=query_timeout)
            finally:
                self._dns_waiters.pop(stream_id, None)

        def quic_event_received(self, event: Any) -> None:
            if not isinstance(event, StreamDataReceived):
                return
            state = self._dns_waiters.get(event.stream_id)
            if state is None:
                return
            waiter, buffer = state
            buffer.extend(event.data)
            if event.end_stream and not waiter.done():
                waiter.set_result(bytes(buffer))

    async def perform() -> dict[str, Any]:
        configuration = QuicConfiguration(is_client=True, alpn_protocols=["doq"])
        configuration.verify_mode = ssl.CERT_REQUIRED
        configure_aioquic_trust(configuration)
        configuration.server_name = server_name
        query_frame = build_doq_query(name, record_type)
        started = time.perf_counter()
        async with connect(
            server,
            port=port,
            configuration=configuration,
            create_protocol=DnsOverQuicProtocol,
            wait_connected=True,
        ) as protocol:
            negotiated_alpn = getattr(getattr(protocol._quic, "tls", None), "alpn_negotiated", None)
            if negotiated_alpn != "doq":
                raise ssl.SSLError("The resolver did not negotiate the required DoQ ALPN identifier")
            quic_connect_ms = round((time.perf_counter() - started) * 1000, 2)
            query_started = time.perf_counter()
            response_frame = await protocol.query(query_frame[2:], timeout)
            query_rtt_ms = round((time.perf_counter() - query_started) * 1000, 2)
            protocol.close()
        if len(response_frame) < 14:
            raise ValueError("DoQ response frame is truncated")
        response_length = struct.unpack("!H", response_frame[:2])[0]
        if response_length != len(response_frame) - 2:
            raise ValueError("DoQ response length does not match the DNS message")
        dns_response = response_frame[2:]
        decoded = parse_dns_response(dns_response, 0)
        return {
            "status": "up", "transport": "dns_over_quic",
            "server": server, "server_name": server_name, "port": port,
            "alpn": negotiated_alpn, "quic_tls": "TLS 1.3",
            "quic_connect_ms": quic_connect_ms, "query_rtt_ms": query_rtt_ms,
            "record_type": record_type.upper(), **decoded,
        }

    try:
        return asyncio.run(asyncio.wait_for(perform(), timeout=timeout * 3 + 1))
    except Exception as exc:
        return {
            "status": "down", "transport": "dns_over_quic",
            "server": server, "server_name": server_name, "port": port,
            "error_type": type(exc).__name__, "error": str(exc)[:240],
        }


def probe_http3(host: str, *, timeout: float = 3.0) -> dict[str, Any]:
    """Attempt a verified HTTP/3 request over QUIC; aioquic is an optional extra."""
    try:
        from aioquic.asyncio.client import connect
        from aioquic.h3.connection import H3_ALPN, H3Connection
        from aioquic.h3.events import DataReceived, HeadersReceived
        from aioquic.asyncio.protocol import QuicConnectionProtocol
        from aioquic.quic.configuration import QuicConfiguration
    except ImportError:
        return {
            "status": "unavailable", "transport": "http3_quic",
            "reason": "Install HTTP/3 support with: pip install discord-api-trace[quic]",
        }

    class Http3Protocol(QuicConnectionProtocol):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self.http = H3Connection(self._quic)
            self.pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
            self.responses: dict[int, dict[str, Any]] = {}

        def quic_event_received(self, event: Any) -> None:
            for h3_event in self.http.handle_event(event):
                if isinstance(h3_event, (HeadersReceived, DataReceived)):
                    stream_id = h3_event.stream_id
                    state = self.responses.setdefault(stream_id, {"headers": [], "body_bytes": 0})
                    if isinstance(h3_event, HeadersReceived):
                        state["headers"] = [(k.decode("ascii", "replace"), v.decode("utf-8", "replace")) for k, v in h3_event.headers]
                    else:
                        state["body_bytes"] += len(h3_event.data)
                    if h3_event.stream_ended:
                        future = self.pending.pop(stream_id, None)
                        if future is not None and not future.done():
                            future.set_result(state)

        async def get(self, request_host: str, request_path: str) -> dict[str, Any]:
            stream_id = self._quic.get_next_available_stream_id()
            future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
            self.pending[stream_id] = future
            self.responses[stream_id] = {"headers": [], "body_bytes": 0}
            headers = [
                (b":method", b"GET"), (b":scheme", b"https"),
                (b":authority", request_host.encode("ascii")),
                (b":path", request_path.encode("ascii")),
                (b"user-agent", b"Discord API Trace network diagnostics"),
            ]
            self.http.send_headers(stream_id=stream_id, headers=headers, end_stream=True)
            self.transmit()
            return await asyncio.wait_for(future, timeout=timeout)

    async def perform() -> dict[str, Any]:
        from urllib.parse import urlsplit as split_url
        path = "/api/v10/gateway" if host.lower() == "discord.com" else "/"
        configuration = QuicConfiguration(is_client=True, alpn_protocols=H3_ALPN)
        configuration.verify_mode = ssl.CERT_REQUIRED
        configure_aioquic_trust(configuration)
        started = time.perf_counter()
        async with connect(
            host, port=443, configuration=configuration,
            create_protocol=Http3Protocol, wait_connected=True,
        ) as protocol:
            negotiated_alpn = getattr(getattr(protocol._quic, "tls", None), "alpn_negotiated", None)
            if negotiated_alpn not in H3_ALPN:
                raise ssl.SSLError("The endpoint did not negotiate an HTTP/3 ALPN identifier")
            connected_ms = round((time.perf_counter() - started) * 1000, 2)
            request_started = time.perf_counter()
            response = await protocol.get(host, path)
            request_ms = round((time.perf_counter() - request_started) * 1000, 2)
            status_header = next((v for k, v in response["headers"] if k == ":status"), None)
            protocol.close()
        return {
            "status": "up" if status_header and int(status_header) < 500 else "degraded",
            "transport": "http3_quic", "host": host, "http_version": "HTTP/3",
            "http_status": int(status_header) if status_header else None,
            "quic_connect_ms": connected_ms, "request_rtt_ms": request_ms,
            "content_bytes": response["body_bytes"], "alpn": negotiated_alpn,
        }

    try:
        result = asyncio.run(asyncio.wait_for(perform(), timeout=timeout * 3 + 1))
        return result
    except Exception as exc:
        return {
            "status": "down", "transport": "http3_quic", "host": host,
            "error_type": type(exc).__name__,
            "error": "HTTP/3 over UDP/443 failed or timed out; UDP may be blocked or HTTP/3 unavailable.",
        }



def probe_dns_over_http3(
    name: str,
    *,
    endpoint: str = "https://cloudflare-dns.com/dns-query",
    provider: str = "Cloudflare DoH3",
    record_type: str = "A",
    timeout: float = 3.0,
) -> dict[str, Any]:
    """Send an RFC 8484 DNS wire-format POST over verified HTTP/3 and QUIC."""
    parsed = urlsplit(endpoint)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError("DoH3 endpoint must be an HTTPS URL")
    try:
        from aioquic.asyncio.client import connect
        from aioquic.asyncio.protocol import QuicConnectionProtocol
        from aioquic.h3.connection import H3_ALPN, H3Connection
        from aioquic.h3.events import DataReceived, HeadersReceived
        from aioquic.quic.configuration import QuicConfiguration
    except ImportError as exc:
        return {
            "status": "unavailable", "transport": "dns_over_http3",
            "reason": "Install QUIC support with: pip install discord-api-trace[quic]",
            "error_type": type(exc).__name__,
        }

    query, transaction_id = build_dns_query(name, record_type)
    authority = parsed.netloc
    request_path = parsed.path or "/dns-query"
    if parsed.query:
        request_path = f"{request_path}?{parsed.query}"

    class DnsHttp3Protocol(QuicConnectionProtocol):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self.http = H3Connection(self._quic)
            self.pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
            self.responses: dict[int, dict[str, Any]] = {}

        def quic_event_received(self, event: Any) -> None:
            for h3_event in self.http.handle_event(event):
                if isinstance(h3_event, (HeadersReceived, DataReceived)):
                    stream_id = h3_event.stream_id
                    state = self.responses.setdefault(
                        stream_id, {"headers": [], "body": bytearray()},
                    )
                    if isinstance(h3_event, HeadersReceived):
                        state["headers"] = [
                            (key.decode("ascii", "replace"), value.decode("utf-8", "replace"))
                            for key, value in h3_event.headers
                        ]
                    else:
                        state["body"].extend(h3_event.data)
                    if h3_event.stream_ended:
                        future = self.pending.pop(stream_id, None)
                        if future is not None and not future.done():
                            state["body"] = bytes(state["body"])
                            future.set_result(state)

        async def post_dns(self, payload: bytes) -> dict[str, Any]:
            stream_id = self._quic.get_next_available_stream_id()
            future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
            self.pending[stream_id] = future
            self.responses[stream_id] = {"headers": [], "body": bytearray()}
            headers = [
                (b":method", b"POST"),
                (b":scheme", b"https"),
                (b":authority", authority.encode("ascii")),
                (b":path", request_path.encode("ascii")),
                (b"accept", b"application/dns-message"),
                (b"content-type", b"application/dns-message"),
                (b"content-length", str(len(payload)).encode("ascii")),
                (b"user-agent", b"Discord API Trace network diagnostics"),
            ]
            self.http.send_headers(stream_id=stream_id, headers=headers, end_stream=False)
            self.http.send_data(stream_id=stream_id, data=payload, end_stream=True)
            self.transmit()
            try:
                return await asyncio.wait_for(future, timeout=timeout)
            finally:
                self.pending.pop(stream_id, None)

    async def perform() -> dict[str, Any]:
        configuration = QuicConfiguration(is_client=True, alpn_protocols=H3_ALPN)
        configuration.verify_mode = ssl.CERT_REQUIRED
        configure_aioquic_trust(configuration)
        configuration.server_name = parsed.hostname
        started = time.perf_counter()
        async with connect(
            parsed.hostname,
            port=parsed.port or 443,
            configuration=configuration,
            create_protocol=DnsHttp3Protocol,
            wait_connected=True,
        ) as protocol:
            negotiated_alpn = getattr(
                getattr(protocol._quic, "tls", None), "alpn_negotiated", None,
            )
            if negotiated_alpn not in H3_ALPN:
                raise ssl.SSLError("The resolver did not negotiate an HTTP/3 ALPN identifier")
            quic_connect_ms = round((time.perf_counter() - started) * 1000, 2)
            query_started = time.perf_counter()
            response = await protocol.post_dns(query)
            query_rtt_ms = round((time.perf_counter() - query_started) * 1000, 2)
            protocol.close()

        status_header = next(
            (value for key, value in response["headers"] if key == ":status"), None,
        )
        content_type = next(
            (value for key, value in response["headers"] if key.lower() == "content-type"),
            "",
        )
        if status_header is None or not 200 <= int(status_header) < 300:
            raise OSError(f"DoH3 resolver returned HTTP status {status_header or 'missing'}")
        if content_type.split(";", 1)[0].strip().lower() != "application/dns-message":
            raise ValueError("DoH3 resolver did not return application/dns-message")
        decoded = parse_dns_response(response["body"], transaction_id)
        return {
            "status": "up", "transport": "dns_over_http3",
            "provider": provider, "endpoint_host": parsed.hostname,
            "http_version": "HTTP/3", "http_status": int(status_header),
            "alpn": negotiated_alpn, "quic_tls": "TLS 1.3",
            "quic_connect_ms": quic_connect_ms, "query_rtt_ms": query_rtt_ms,
            "record_type": record_type.upper(), **decoded,
        }

    try:
        return asyncio.run(asyncio.wait_for(perform(), timeout=timeout * 3 + 1))
    except Exception as exc:
        return {
            "status": "down", "transport": "dns_over_http3",
            "provider": provider, "endpoint_host": parsed.hostname,
            "error_type": type(exc).__name__, "error": str(exc)[:240],
        }


def _safe_probe(name: str, protocol: str, operation: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    try:
        result = operation()
        return {"name": name, "protocol": protocol, **result}
    except Exception as exc:
        import re

        if is_certificate_verification_error(exc):
            message = (
                "TLS certificate verification failed: the server or HTTPS-inspection proxy "
                "presented an untrusted/self-signed certificate chain. Install the verified "
                "issuing root CA in the operating-system trust store or configure an approved "
                "PEM bundle with SSL_CERT_FILE or DISCORD_API_TRACE_CA_FILE. Keep hostname and "
                "certificate verification enabled."
            )
        elif is_dns_resolution_error(exc):
            message = (
                "DNS name resolution failed. Windows error 11001 is WSAHOST_NOT_FOUND; check "
                "Get-DnsClientServerAddress, VPN/corporate DNS policy, resolver reachability, "
                "then run ipconfig /flushdns and retry. The monitor uses bounded AF_UNSPEC retries."
            )
        else:
            message = str(exc)
        message = re.sub(
            r"(?i)(https?|socks5h?)://[^/@\s]+@",
            r"\1://[redacted]@",
            message,
        )
        return {
            "name": name, "protocol": protocol, "status": "down",
            "error_type": type(exc).__name__, "error": message[:240],
        }

def run_network_diagnostics(
    host: str = "discord.com", *, timeout: float = 3.0, samples: int = 3,
    include_udp: bool = True, include_doh: bool = True, include_dot: bool = True,
    include_icmp: bool = True, include_websocket: bool = True,
    include_http3: bool = True, include_doq: bool = True,
    include_path: bool = True, include_doh3: bool = True,
) -> dict[str, Any]:
    """Run bounded ICMP, DNS, IPv4/IPv6 TCP, UDP, TLS, HTTPS, WSS and QUIC diagnostics."""
    if not host or any(char.isspace() for char in host) or "/" in host:
        raise ValueError("host must be a hostname, not a URL or path")
    if not 0.2 <= timeout <= 30 or not 1 <= samples <= 10:
        raise ValueError("timeout must be 0.2–30 seconds and samples 1–10")

    # Resolve A and AAAA together once. Querying AF_INET6 then AF_INET
    # separately can trigger WSAHOST_NOT_FOUND (11001) on affected Windows
    # DNS search-suffix configurations; all per-family diagnostics are derived
    # from this single AF_UNSPEC result.
    dns_answers, dns_ms, dns_error, dns_attempts = resolve_address_info(
        host,
        443,
        socktype=socket.SOCK_STREAM,
    )
    ipv4_addresses = list(dict.fromkeys(
        str(item[4][0]) for item in dns_answers if item[0] == socket.AF_INET
    ))
    ipv6_addresses = list(dict.fromkeys(
        str(item[4][0]) for item in dns_answers if item[0] == socket.AF_INET6
    ))
    all_addresses = list(dict.fromkeys(ipv4_addresses + ipv6_addresses))

    def system_dns() -> dict[str, Any]:
        return {
            "status": "up" if all_addresses else "down",
            "transport": "system_dns",
            "rtt_ms": dns_ms,
            "ipv4": ipv4_addresses,
            "ipv6": ipv6_addresses,
            "attempts": dns_attempts,
            "error": str(dns_error)[:240] if dns_error else None,
        }

    def addresses_for_family(family: int) -> list[str]:
        return ipv6_addresses if family == socket.AF_INET6 else ipv4_addresses

    jobs: list[tuple[str, str, Callable[[], dict[str, Any]]]] = [
        ("System DNS", "DNS", system_dns),
        ("TCP connect · dual stack", "TCP", lambda: probe_tcp_connect(
            host, addresses=all_addresses,
            port=443, samples=samples, timeout=timeout,
        )),
        ("TLS handshake", "TLS", lambda: probe_tls_handshake(host, timeout=timeout)),
        ("HTTPS · HTTP/1.1", "HTTPS", lambda: probe_http(host, http2=False, timeout=timeout)),
        ("HTTPS · HTTP/2", "HTTPS", lambda: probe_http(host, http2=True, timeout=timeout)),
    ]
    jobs.append((
        "TCP Happy Eyeballs v2", "TCP",
        lambda: probe_happy_eyeballs(
            host,
            port=443,
            timeout=timeout,
            resolver=lambda _host, _port, _family, _socktype: dns_answers,
        ),
    ))
    if include_path:
        jobs.append((
            "Route trace", "PATH",
            lambda: probe_route_trace(host, timeout=timeout, max_hops=8),
        ))
    for family, label in ((socket.AF_INET, "IPv4"), (socket.AF_INET6, "IPv6")):
        jobs.append((
            f"TCP {label}", "TCP",
            lambda selected_family=family: probe_tcp_connect(
                host, addresses=addresses_for_family(selected_family),
                port=443, samples=samples, timeout=timeout,
            ),
        ))
    if include_icmp:
        jobs.append((
            "ICMP Echo", "ICMP",
            lambda: probe_icmp_echo(
                host,
                addresses=all_addresses,
                samples=samples,
                timeout=timeout,
            ),
        ))
    for resolver in DNS_RESOLVERS:
        jobs.append((
            f"DNS · {resolver['name']} UDP", "DNS/UDP",
            lambda item=resolver: probe_dns_server(item["ip"], host, transport="udp", timeout=timeout),
        ))
        jobs.append((
            f"DNS · {resolver['name']} TCP", "DNS/TCP",
            lambda item=resolver: probe_dns_server(item["ip"], host, transport="tcp", timeout=timeout),
        ))
    # Explicitly test modern AAAA, SVCB (type 64), and HTTPS (type 65) records as well as A.
    jobs.extend([
        ("DNS · Cloudflare AAAA UDP", "DNS/UDP",
         lambda: probe_dns_server("1.1.1.1", host, transport="udp", record_type="AAAA", timeout=timeout)),
        ("DNS · Cloudflare SVCB UDP", "DNS/UDP",
         lambda: probe_dns_server("1.1.1.1", host, transport="udp", record_type="SVCB", timeout=timeout)),
        ("DNS · Cloudflare HTTPS/SVCB UDP", "DNS/UDP",
         lambda: probe_dns_server("1.1.1.1", host, transport="udp", record_type="HTTPS", timeout=timeout)),
    ])
    if include_dot:
        resolver = DNS_RESOLVERS[0]
        jobs.extend([
            ("DNS · Cloudflare DoT", "DNS/TLS",
             lambda item=resolver: probe_dns_over_tls(
                 item["ip"], item["tls_name"], host, timeout=timeout,
             )),
            ("DNS · Cloudflare DoT SVCB", "DNS/TLS",
             lambda item=resolver: probe_dns_over_tls(
                 item["ip"], item["tls_name"], host, record_type="SVCB", timeout=timeout,
             )),
        ])
    if include_doh:
        for resolver in DOH_RESOLVERS:
            jobs.append((
                resolver["name"], "DNS/HTTPS",
                lambda item=resolver: probe_dns_over_https(
                    item["url"], item["name"], host, timeout=timeout,
                ),
            ))
        jobs.extend([
            ("DNS · Cloudflare DoH SVCB", "DNS/HTTPS",
             lambda: probe_dns_over_https(
                 DOH_RESOLVERS[0]["url"], DOH_RESOLVERS[0]["name"], host,
                 record_type="SVCB", timeout=timeout,
             )),
            ("DNS · Cloudflare DoH HTTPS/SVCB", "DNS/HTTPS",
             lambda: probe_dns_over_https(
                 DOH_RESOLVERS[0]["url"], DOH_RESOLVERS[0]["name"], host,
                 record_type="HTTPS", timeout=timeout,
             )),
        ])
    if include_udp:
        for label, stun_host, stun_port in STUN_SERVERS:
            jobs.append((
                label, "UDP/STUN",
                lambda h=stun_host, p=stun_port: probe_stun(
                    h, p, timeout=timeout, samples=samples,
                ),
            ))
    if include_websocket:
        jobs.append((
            "Discord Gateway WebSocket", "WSS",
            lambda: probe_gateway_websocket(timeout=timeout),
        ))
    if include_doq:
        jobs.append((
            "DNS · Quad9 DNS-over-QUIC", "DNS/QUIC",
            lambda: probe_dns_over_quic(host, timeout=timeout),
        ))
    if include_doh3:
        jobs.append((
            "DNS · Cloudflare DoH3", "DNS/HTTP/3",
            lambda: probe_dns_over_http3(host, timeout=timeout),
        ))
    if include_http3:
        jobs.append((
            "HTTPS · HTTP/3 (QUIC)", "HTTP/3",
            lambda: probe_http3(host, timeout=timeout),
        ))

    with ThreadPoolExecutor(max_workers=min(12, len(jobs))) as executor:
        probes = list(executor.map(
            lambda job: _safe_probe(job[0], job[1], job[2]), jobs,
        ))
    for result in probes:
        if result.get("status") == "up":
            result["status"] = "up"
    return {
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "host": host, "timeout_seconds": timeout, "samples": samples,
        "probes": probes,
        "summary": {
            "up": sum(item.get("status") == "up" for item in probes),
            "degraded": sum(item.get("status") == "degraded" for item in probes),
            "down": sum(item.get("status") == "down" for item in probes),
            "unavailable": sum(item.get("status") == "unavailable" for item in probes),
        },
        "notes": [
            "Direct TCP/TLS/DNS/UDP probes bypass HTTP proxy settings; HTTP(S) probes honour HTTPX environment proxy settings.",
            "DNSSEC AD is reported from the resolver; this tool does not perform local DNSSEC chain validation.",
            "UDP RTT requires an application response and is measured with DNS or STUN, not arbitrary empty UDP datagrams.",
            "HTTP/3 uses QUIC over UDP/443 and requires the optional aioquic extra.",
            "DNS-over-HTTP/3 sends DNS wire-format POST requests over QUIC/UDP 443 and requires the optional aioquic extra.",
            "Happy Eyeballs v2 races resolver-preferred IPv6/IPv4 TCP candidates with a bounded 250 ms connection-attempt delay.",
            "Route trace uses a bounded OS-native traceroute utility; intermediate hops may suppress or rate-limit replies.",
            "DNS-over-QUIC uses ALPN doq over Quad9 9.9.9.9/UDP port 853 with dns.quad9.net certificate authentication and requires the optional aioquic extra.",
            "HTTPS/SVCB ECH parameter presence reports DNS advertisement only; it does not prove ECH negotiation.",
        ],
    }
