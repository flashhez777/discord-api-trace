"""Live Discord service telemetry from public endpoints and the official status page.

The monitor uses one local network vantage point. Worldwide Voice-region health is
reported exactly as Discord publishes it on its Statuspage component tree.
"""

from __future__ import annotations

import errno
import json
import logging
import math
import os
from contextlib import contextmanager
from email.utils import parsedate_to_datetime
import socket
import ssl
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median
from typing import Any, Callable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from urllib.request import getproxies

import httpx

from . import __version__
from .network import probe_tcp_connect
from .state import StateStore

logger = logging.getLogger("discord_api_trace.telemetry")

STATUS_SUMMARY_URL = "https://discordstatus.com/api/v2/summary.json"
GATEWAY_API_URL = "https://discord.com/api/v10/gateway"


@dataclass(frozen=True, slots=True)
class HttpTarget:
    id: str
    label: str
    category: str
    url: str
    allow_client_error: bool = False
    parse_json: bool = False
    max_body_bytes: int = 256_000
    expected_content_type: str | None = None
    expected_image_format: str | None = None
    measure_tcp_connect: bool = True
    connect_timeout: float = 12.0
    read_timeout: float = 20.0
    write_timeout: float = 10.0
    pool_timeout: float = 10.0
    connect_retries: int = 1
    read_retries: int = 0

    def __post_init__(self) -> None:
        if self.max_body_bytes < 1:
            raise ValueError("max_body_bytes must be positive")
        for name in ("connect_timeout", "read_timeout", "write_timeout", "pool_timeout"):
            value = getattr(self, name)
            if not math.isfinite(value) or value <= 0:
                raise ValueError(f"{name} must be a finite positive number")
        if self.connect_retries < 0:
            raise ValueError("connect_retries must be non-negative")
        if self.read_retries < 0:
            raise ValueError("read_retries must be non-negative")


HTTP_TARGETS = (
    HttpTarget("discord-web", "Discord Web", "web", "https://discord.com/", read_retries=1),
    HttpTarget(
        "discord-api",
        "Discord REST API / Get Gateway",
        "api",
        GATEWAY_API_URL,
        parse_json=True,
        max_body_bytes=2_000_000,
    ),
    HttpTarget(
        "discord-docs",
        "Discord Developer Documentation",
        "documentation",
        "https://docs.discord.com/developers/reference",
    ),
    HttpTarget(
        "discord-cdn",
        "Discord CDN",
        "cdn",
        "https://cdn.discordapp.com/",
        allow_client_error=True,
    ),
    HttpTarget(
        "discord-cdn-avif",
        "Discord CDN AVIF Image Output",
        "cdn",
        "https://cdn.discordapp.com/icons/613425648685547541/a_bfb2cf26ad02a48775b9f73abf1fd6f6.avif?size=64&animated=true",
        max_body_bytes=64_000,
        expected_content_type="image/avif",
        expected_image_format="avif",
        measure_tcp_connect=False,
    ),
    HttpTarget(
        "discord-media-proxy",
        "Discord Media Proxy",
        "media",
        "https://media.discordapp.net/",
        allow_client_error=True,
    ),
    HttpTarget(
        "discord-invites",
        "Discord Invite Edge",
        "edge",
        "https://discord.gg/",
    ),
    HttpTarget(
        "discord-status",
        "Discord Official Status API",
        "status",
        STATUS_SUMMARY_URL,
        parse_json=True,
        max_body_bytes=2_000_000,
    ),
    HttpTarget(
        "discord-status-incidents",
        "Discord Recent Incident History",
        "status-history",
        "https://discordstatus.com/api/v2/incidents.json",
        parse_json=True,
        max_body_bytes=2_000_000,
        connect_timeout=20.0,
        read_timeout=30.0,
        connect_retries=2,
    ),
    HttpTarget(
        "discord-status-maintenances",
        "Discord Recent Maintenance History",
        "status-history",
        "https://discordstatus.com/api/v2/scheduled-maintenances.json",
        parse_json=True,
        max_body_bytes=2_000_000,
        connect_timeout=20.0,
        read_timeout=30.0,
        connect_retries=2,
    ),
)

VOICE_GROUP_NAME = "voice"
EVENT_HISTORY_LIMIT = 10_000
TELEMETRY_HISTORY_LIMIT = 2_880
STATUS_HISTORY_REFRESH_SECONDS = 300
STATUS_HISTORY_RETRY_SECONDS = 60


def proxy_configuration_summary() -> dict[str, Any]:
    """Describe configured HTTP and WebSocket proxy routes without exposing endpoints or credentials."""
    system_proxies = getproxies()

    def describe(environment_names: tuple[str, ...], system_names: tuple[str, ...]) -> dict[str, Any]:
        value: str | None = None
        source = "direct"
        for name in environment_names:
            candidate = os.environ.get(name) or os.environ.get(name.lower())
            if candidate and candidate.strip():
                value = candidate.strip()
                source = "environment"
                break
        if value is None:
            for name in system_names:
                candidate = system_proxies.get(name)
                if candidate and str(candidate).strip():
                    value = str(candidate).strip()
                    source = "system"
                    break
        if value is None:
            return {"enabled": False, "source": "direct", "scheme": None}
        scheme = urlsplit(value).scheme.casefold() or "unspecified"
        if scheme not in {"http", "https", "socks4", "socks4a", "socks5", "socks5h"}:
            scheme = "unspecified"
        return {"enabled": True, "source": source, "scheme": scheme}

    return {
        # HTTPX uses environment proxy variables when trust_env=True; it does not
        # consume the Windows registry / macOS system proxy map directly.
        "https": describe(("HTTPS_PROXY", "ALL_PROXY"), ()),
        "websocket": describe(
            ("WSS_PROXY", "HTTPS_PROXY", "ALL_PROXY"),
            ("wss", "https", "all"),
        ),
        "direct_diagnostics": {
            "transport": "direct",
            "uses_proxy": False,
            "note": "Raw TCP, UDP, ICMP and route measurements remain direct network-vantage tests.",
        },
        "tls_verification": "required",
        "bypass": "NO_PROXY and operating-system proxy bypass rules are respected by supported clients.",
    }


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


DNS_RESOLUTION_MAX_ATTEMPTS = 5
DNS_RESOLUTION_RETRY_DELAYS = (0.2, 0.4, 0.8, 1.2)
CA_FILE_ENV_VARS = ("SSL_CERT_FILE", "DISCORD_API_TRACE_CA_FILE")
CA_DIR_ENV_VARS = ("SSL_CERT_DIR",)


def _exception_chain(exc: BaseException) -> list[BaseException]:
    """Return an exception and its causal/context chain without looping."""
    chain: list[BaseException] = []
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen and len(chain) < 12:
        chain.append(current)
        seen.add(id(current))
        current = current.__cause__ if current.__cause__ is not None else current.__context__
    return chain


def _exception_chain_text(exc: BaseException) -> str:
    return " | ".join(str(item) for item in _exception_chain(exc)).casefold()


def _is_certificate_verification_error(exc: BaseException) -> bool:
    """Recognize certificate/hostname trust failures anywhere in an exception chain."""
    markers = (
        "certificate_verify_failed",
        "certificate verify failed",
        "self-signed certificate",
        "unable to get local issuer certificate",
        "hostname mismatch",
        "certificate has expired",
        "certificate is not yet valid",
    )
    return any(
        isinstance(item, ssl.SSLCertVerificationError)
        or any(marker in str(item).casefold() for marker in markers)
        for item in _exception_chain(exc)
    )


def _is_dns_resolution_error(exc: BaseException) -> bool:
    """Recognize OS resolver failures even when wrapped by HTTP/WebSocket libraries."""
    if any(isinstance(item, socket.gaierror) for item in _exception_chain(exc)):
        return True
    lowered = _exception_chain_text(exc)
    return (
        "getaddrinfo failed" in lowered
        or "temporary failure in name resolution" in lowered
        or "name or service not known" in lowered
        or "nodename nor servname provided" in lowered
        or "wsa host not found" in lowered
    )


def _is_retryable_dns_error(exc: BaseException) -> bool:
    """Retry transient resolver failures, including Windows WSAHOST_NOT_FOUND 11001.

    WSAHOST_NOT_FOUND can be produced by Windows DNS-client/search-list behavior
    and intermittent resolver failures. Other permanent EAI_* results are not
    retried, avoiding repeated waits for invalid hostnames.
    """
    for item in _exception_chain(exc):
        code = getattr(item, "winerror", None)
        if code in (11001, 11002):
            return True
        if isinstance(item, socket.gaierror):
            if item.errno in (
                getattr(socket, "EAI_AGAIN", object()),
                11001,
                11002,
            ):
                return True
        lowered = str(item).casefold()
        if (
            "temporary failure in name resolution" in lowered
            or "temporary failure" in lowered and "name resolution" in lowered
            or "getaddrinfo failed" in lowered
            or "wsa host not found" in lowered
        ):
            return True
    return False


def _configured_ca_locations() -> list[tuple[str, Path, str]]:
    """Return configured additional CA locations, with environment expansion."""
    locations: list[tuple[str, Path, str]] = []
    seen: set[str] = set()
    for env_name, kind in (
        *((name, "file") for name in CA_FILE_ENV_VARS),
        *((name, "directory") for name in CA_DIR_ENV_VARS),
    ):
        raw = os.environ.get(env_name, "").strip()
        if not raw:
            continue
        path = Path(os.path.expandvars(raw)).expanduser()
        key = os.path.normcase(os.path.abspath(path))
        if key in seen:
            continue
        seen.add(key)
        locations.append((env_name, path, kind))
    return locations


def tls_trust_configuration_summary() -> dict[str, Any]:
    """Describe CA configuration without exposing private filesystem paths."""
    sources: dict[str, dict[str, bool]] = {}
    for env_name, kind in (
        *((name, "file") for name in CA_FILE_ENV_VARS),
        *((name, "directory") for name in CA_DIR_ENV_VARS),
    ):
        raw = os.environ.get(env_name, "").strip()
        if not raw:
            sources[env_name] = {"configured": False, "available": False}
            continue
        path = Path(os.path.expandvars(raw)).expanduser()
        available = path.is_file() if kind == "file" else path.is_dir()
        sources[env_name] = {"configured": True, "available": available}
    return {
        "verification": "required",
        "system_trust_store": True,
        "additional_ca_sources": sources,
    }


def resolve_host(host: str) -> tuple[list[str], float, str | None]:
    """Resolve A/AAAA addresses through AF_UNSPEC with bounded transient retries."""
    started = time.perf_counter()
    last_error: OSError | None = None
    attempts = 0
    for attempt in range(DNS_RESOLUTION_MAX_ATTEMPTS):
        attempts = attempt + 1
        try:
            # AF_UNSPEC lets Windows return A and AAAA results in one resolver
            # call; splitting family lookups can trigger WSAHOST_NOT_FOUND on
            # affected Windows DNS-client/search-suffix configurations.
            answers = socket.getaddrinfo(
                host,
                443,
                family=socket.AF_UNSPEC,
                type=socket.SOCK_STREAM,
            )
            addresses = list(dict.fromkeys(str(item[4][0]) for item in answers if item and item[4]))
            elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
            if not addresses:
                return [], elapsed_ms, "The system DNS resolver returned no A/AAAA addresses."
            return addresses, elapsed_ms, None
        except OSError as exc:
            last_error = exc
            if attempt >= DNS_RESOLUTION_MAX_ATTEMPTS - 1 or not _is_retryable_dns_error(exc):
                break
            time.sleep(DNS_RESOLUTION_RETRY_DELAYS[attempt])

    elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
    detail = str(last_error)[:300] if last_error else "Unknown resolver failure"
    message = (
        f"DNS name resolution failed in the operating-system resolver after {attempts} "
        f"attempt(s): {detail}. Check the active adapter's configured DNS server, "
        "VPN/corporate DNS policy, and resolver connectivity. On Windows, error 11001 "
        "is WSAHOST_NOT_FOUND; inspect Get-DnsClientServerAddress, run "
        "ipconfig /flushdns, and retest. Discord API Trace uses AF_UNSPEC to request "
        "IPv4 and IPv6 answers together and retries transient resolver failures."
    )
    return [], elapsed_ms, message


def _create_verified_ssl_context() -> ssl.SSLContext:
    """Create a verified TLS context backed by the native OS CA store.

    truststore uses Windows CryptoAPI, macOS Security.framework, and the system
    OpenSSL trust configuration on Linux. Approved custom CA files/directories
    are additive to the OS store and never turn off certificate verification.
    """
    import truststore

    context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.verify_mode = ssl.CERT_REQUIRED
    context.check_hostname = True

    for env_name, path, kind in _configured_ca_locations():
        valid_location = path.is_file() if kind == "file" else path.is_dir()
        if not valid_location:
            expected = "PEM CA bundle file" if kind == "file" else "OpenSSL-hashed CA directory"
            raise ValueError(
                f"{env_name} is configured but does not point to an existing {expected}. "
                "TLS certificate verification remains enabled."
            )
        try:
            if kind == "file":
                context.load_verify_locations(cafile=str(path))
            else:
                context.load_verify_locations(capath=str(path))
        except (OSError, ssl.SSLError) as exc:
            raise ValueError(
                f"{env_name} could not be loaded as an additional trusted CA location. "
                "Check that it contains valid CA certificates; TLS verification remains enabled."
            ) from exc

    return context


def _tls_metadata(response: httpx.Response) -> dict[str, Any]:
    """Read negotiated TLS details from httpcore when the transport exposes them."""
    result: dict[str, Any] = {}
    try:
        stream = response.extensions.get("network_stream")
        ssl_object = stream.get_extra_info("ssl_object") if stream is not None else None
        if ssl_object is None:
            return result
        result["version"] = ssl_object.version()
        cipher = ssl_object.cipher()
        if cipher:
            result["cipher"] = cipher[0]
        certificate = ssl_object.getpeercert()
        not_after = certificate.get("notAfter") if isinstance(certificate, dict) else None
        if not_after:
            expiry = datetime.fromtimestamp(ssl.cert_time_to_seconds(not_after), timezone.utc)
            result["expires_at"] = expiry.isoformat(timespec="seconds")
            result["days_remaining"] = round(
                (expiry - datetime.now(timezone.utc)).total_seconds() / 86_400,
                2,
            )
    except (AttributeError, OSError, TypeError, ValueError, ssl.SSLError):
        logger.debug("TLS metadata was not available for %s", response.url)
    return result


def _parse_nonnegative_float(value: Any) -> float | None:
    """Parse a finite, non-negative numeric HTTP value."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(parsed) or parsed < 0:
        return None
    return parsed


def _parse_retry_after(value: str | None) -> float | None:
    if not value:
        return None
    try:
        parsed = float(value.strip())
        return parsed if math.isfinite(parsed) and parsed >= 0 else None
    except ValueError:
        try:
            expiry = parsedate_to_datetime(value)
            if expiry.tzinfo is None:
                expiry = expiry.replace(tzinfo=timezone.utc)
            return max(0.0, (expiry - datetime.now(timezone.utc)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return None


def _is_avif_payload(body: bytes) -> bool:
    """Validate the ISO BMFF ftyp box instead of trusting Content-Type alone."""
    if len(body) < 16 or body[4:8] != b"ftyp":
        return False

    box_size = int.from_bytes(body[:4], "big")
    if box_size == 1:
        # Extended-size box: largesize precedes the major brand.
        if len(body) < 24:
            return False
        box_size = int.from_bytes(body[8:16], "big")
        major_brand_offset = 16
        compatible_brands_offset = 24
    else:
        major_brand_offset = 8
        compatible_brands_offset = 16
        if box_size == 0:
            box_size = len(body)
        elif box_size < compatible_brands_offset:
            return False

    if len(body) < major_brand_offset + 4:
        return False

    brands = [body[major_brand_offset : major_brand_offset + 4]]
    available_end = min(len(body), box_size)
    brands.extend(
        body[offset : offset + 4]
        for offset in range(compatible_brands_offset, available_end - 3, 4)
    )
    return any(brand in {b"avif", b"avis"} for brand in brands)



def _uses_tls_https_proxy() -> bool:
    """Return whether HTTPX will see an HTTPS-scheme proxy for HTTPS targets."""
    proxies = getproxies()
    proxy = proxies.get("https") or proxies.get("all")
    return bool(proxy and urlsplit(str(proxy)).scheme.casefold() == "https")


def _uses_tls_websocket_proxy() -> bool:
    """Return whether websockets will use an HTTPS-scheme proxy for WSS."""
    for name in ("WSS_PROXY", "wss_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"):
        value = os.environ.get(name)
        if value and urlsplit(value).scheme.casefold() == "https":
            return True
    proxies = getproxies()
    proxy = proxies.get("wss") or proxies.get("https") or proxies.get("all")
    return bool(proxy and urlsplit(str(proxy)).scheme.casefold() == "https")


def _transport_error_message(exc: BaseException, *, transport: str = "https") -> str:
    """Return actionable network diagnostics without exposing proxy credentials."""
    websocket_transport = transport == "websocket"
    https_proxy = _uses_tls_websocket_proxy() if websocket_transport else _uses_tls_https_proxy()
    proxy_name = "WSS_PROXY" if websocket_transport else "HTTPS_PROXY"
    lowered = _exception_chain_text(exc)
    if _is_certificate_verification_error(exc):
        return (
            "TLS certificate verification failed: the peer or HTTPS-inspection proxy "
            "presented a certificate chain with an untrusted/self-signed issuer. The monitor "
            "uses the native system certificate trust store plus optional SSL_CERT_FILE, "
            "SSL_CERT_DIR, or DISCORD_API_TRACE_CA_FILE locations. Obtain the organization's "
            "root CA and verify its SHA-256 fingerprint with the network/security administrator, "
            "then install the issuing root CA in the system Trusted Root store or provide "
            "its PEM bundle through one of those variables. Restart the monitor after changing "
            "trust settings. Do not install an unverified certificate. Do not disable "
            "certificate verification or hostname checking."
        )
    if _is_dns_resolution_error(exc):
        return (
            "DNS name resolution failed: the operating-system resolver could not resolve "
            "the destination hostname (including Windows WSAHOST_NOT_FOUND 11001). Check the "
            "active adapter's configured DNS server, VPN/corporate DNS policy and resolver "
            "connectivity. On Windows, inspect Get-DnsClientServerAddress, run "
            "ipconfig /flushdns, and retest. The monitor retries bounded transient failures."
        )
    handshake_timeout = (
        "handshake operation timed out" in lowered
        or ("_ssl.c:" in lowered and "timed out" in lowered)
    )
    if handshake_timeout:
        if https_proxy:
            return (
                f"The TLS handshake timed out. {proxy_name} uses an HTTPS-scheme proxy; "
                f"if that proxy listener only supports plain HTTP CONNECT, configure {proxy_name} "
                "with an http:// proxy URL. The destination remains HTTPS/WSS and certificate-verified."
            )
        return (
            "The TLS handshake timed out before response headers arrived. Check proxy/VPN "
            "routing, outbound TCP/443, DNS, IPv4/IPv6 reachability, the system clock, and "
            "the trusted CA chain. Keep certificate verification enabled."
        )
    if isinstance(exc, httpx.ProxyError):
        message = f"The configured proxy for {proxy_name} failed while negotiating the HTTPS/WSS tunnel or TLS connection."
        if https_proxy:
            message += (
                f" {proxy_name} uses an HTTPS-scheme proxy; for a conventional HTTP CONNECT "
                f"proxy, set {proxy_name} to an http:// proxy URL. Destination TLS remains "
                "certificate-verified."
            )
        else:
            message += (
                f" Check {proxy_name}/ALL_PROXY, whether the proxy supports HTTP CONNECT, "
                "and whether its certificate chain is trusted."
            )
        return message
    if isinstance(exc, httpx.ConnectTimeout):
        if https_proxy:
            return (
                "The TCP/TLS connection timed out. HTTPS_PROXY uses an HTTPS-scheme proxy; "
                "when the proxy only supports HTTP CONNECT, configure its URL with an http:// "
                "scheme. Keep destination TLS certificate verification enabled."
            )
        return (
            "The TCP/TLS connection timed out before response headers arrived. Check proxy/VPN "
            "routing, DNS, firewall inspection, IPv4/IPv6 reachability, and the remote edge."
        )
    if isinstance(exc, httpx.ReadTimeout):
        return (
            "The server or configured proxy did not deliver response data before the read-idle "
            "timeout expired. Repeated failures indicate a stalled or lossy route; check "
            "HTTPS_PROXY/ALL_PROXY, VPN routing and packet loss. A read timeout alone does not "
            "establish a Discord-wide outage."
        )
    if isinstance(exc, httpx.PoolTimeout):
        return "The HTTP connection pool was saturated; reduce probe concurrency or increase pool capacity."
    if isinstance(exc, httpx.ConnectError):
        return (
            "The TCP/TLS connection could not be established. Check DNS answers, proxy/VPN routing, "
            "firewall rules, certificate inspection, and IPv4/IPv6 connectivity."
        )
    if isinstance(exc, ssl.SSLError):
        return (
            "TLS negotiation or certificate validation failed. Check the system clock, trusted CA "
            "store, HTTPS inspection proxy, and supported TLS versions; do not disable certificate validation."
        )
    return f"{type(exc).__name__}: {str(exc)[:300]}"


@contextmanager
def _stream_with_connect_retries(
    client: httpx.Client,
    target: HttpTarget,
    headers: dict[str, str],
):
    """Retry safe GET requests only when connection/TLS setup fails before headers."""
    timeout = httpx.Timeout(
        timeout=max(target.connect_timeout, target.read_timeout),
        connect=target.connect_timeout,
        read=target.read_timeout,
        write=target.write_timeout,
        pool=target.pool_timeout,
    )
    retryable = (httpx.ConnectTimeout, httpx.ConnectError, httpx.ProxyError)
    for attempt in range(target.connect_retries + 1):
        response_started = False
        try:
            with client.stream("GET", target.url, headers=headers, timeout=timeout) as response:
                response_started = True
                yield response
            return
        except retryable as exc:
            if (
                response_started
                or attempt >= target.connect_retries
                or _is_certificate_verification_error(exc)
                or (_is_dns_resolution_error(exc) and not _is_retryable_dns_error(exc))
            ):
                raise
            delay = min(0.25 * (2**attempt), 1.0)
            logger.debug(
                "Retrying %s after connection setup failure (%d/%d): %s",
                target.id,
                attempt + 1,
                target.connect_retries,
                _transport_error_message(exc),
            )
            time.sleep(delay)


def create_http_client() -> httpx.Client:
    """Build a pooled HTTP client using OS-trusted CAs and configured proxies."""
    return httpx.Client(
        verify=_create_verified_ssl_context(),
        timeout=httpx.Timeout(connect=12.0, read=20.0, write=10.0, pool=10.0),
        follow_redirects=True,
        limits=httpx.Limits(
            max_connections=16,
            max_keepalive_connections=12,
            keepalive_expiry=20.0,
        ),
        trust_env=True,
        headers={
            "User-Agent": f"discord-api-trace/{__version__}",
            "Accept": "application/json, text/html;q=0.9, */*;q=0.8",
        },
    )


def _probe_http_once(
    client: httpx.Client,
    target: HttpTarget,
    resolver: Callable[[str], tuple[list[str], float, str | None]],
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    parts = urlsplit(target.url)
    host = parts.hostname or ""
    addresses, dns_ms, dns_error = resolver(host)

    # Direct TCP connect probes are intentionally kept separate from the
    # configured HTTP client's path (which may use a proxy). The history API
    # shares the Statuspage host and is not sampled again on every watch tick.
    if target.category == "status-history" or not target.measure_tcp_connect:
        shared_host_reason = (
            "Shared Statuspage host was measured by the summary probe"
            if target.category == "status-history"
            else "Primary CDN probe already measured this host"
        )
        tcp_connect = {
            "status": "skipped",
            "transport": "direct_tcp_connect",
            "host": host,
            "port": parts.port or 443,
            "attempts": 0,
            "successes": 0,
            "packet_loss_pct": None,
            "samples_ms": [],
            "avg_ms": None,
            "error": shared_host_reason,
        }
    else:
        tcp_connect = probe_tcp_connect(
            host,
            addresses=addresses,
            port=parts.port or 443,
            samples=3,
            timeout=1.5,
        )

    request_started = time.perf_counter()
    payload: dict[str, Any] | None = None
    body = bytearray()
    body_truncated = False
    ttfb_ms: float | None = None
    download_ms: float | None = None
    headers = {"Range": f"bytes=0-{target.max_body_bytes - 1}"} if not target.parse_json else {}
    if target.id == "discord-api":
        headers["User-Agent"] = (
            f"DiscordBot (https://github.com/flashhez777/discord-api-trace, {__version__})"
        )

    try:
        with _stream_with_connect_retries(client, target, headers) as response:
            # TTFB ends when response headers are available; it excludes body download.
            ttfb_ms = round((time.perf_counter() - request_started) * 1000, 2)
            download_started = time.perf_counter()
            for chunk in response.iter_bytes():
                remaining = target.max_body_bytes + 1 - len(body)
                if remaining <= 0:
                    body_truncated = True
                    break
                if len(chunk) > remaining:
                    body.extend(chunk[:remaining])
                    body_truncated = True
                    break
                body.extend(chunk)
                if len(body) > target.max_body_bytes:
                    body_truncated = True
                    break
            download_ms = round((time.perf_counter() - download_started) * 1000, 2)

            elapsed_ms = round((time.perf_counter() - request_started) * 1000, 2)
            code = response.status_code
            if code == 429:
                state = "degraded"
                classification = "rate_limited"
            elif code < 400 or (target.allow_client_error and code < 500):
                state = "up"
                classification = "success"
            elif code < 500:
                state = "degraded"
                classification = "client_error"
            else:
                state = "down"
                classification = "server_error"

            error: str | None = None
            if body_truncated and target.parse_json:
                state = "degraded"
                error = f"Response exceeded the {target.max_body_bytes}-byte JSON body limit"
            elif target.parse_json and code < 400:
                try:
                    value = json.loads(bytes(body))
                    if not isinstance(value, dict):
                        raise ValueError("JSON root was not an object")
                    payload = value
                    if target.id == "discord-api":
                        gateway_url = value.get("url")
                        if not isinstance(gateway_url, str) or not gateway_url.startswith("wss://"):
                            state = "degraded"
                            classification = "invalid_gateway_response"
                            error = "Get Gateway response did not contain a valid WSS URL"
                    elif target.id == "discord-status":
                        parse_status_summary(value)
                    elif target.id == "discord-status-incidents":
                        if not isinstance(value.get("incidents"), list):
                            raise ValueError("Incident history response is missing the incidents array")
                    elif target.id == "discord-status-maintenances":
                        if not isinstance(value.get("scheduled_maintenances"), list):
                            raise ValueError("Maintenance history response is missing its array")
                except (ValueError, json.JSONDecodeError) as exc:
                    payload = None
                    state = "degraded"
                    classification = "invalid_json"
                    error = f"Invalid JSON/status response: {exc}"

            if target.expected_content_type and code < 400:
                actual_content_type = (
                    response.headers.get("content-type", "").split(";", 1)[0].strip().casefold()
                )
                expected_content_type = target.expected_content_type.strip().casefold()
                if actual_content_type != expected_content_type:
                    state = "degraded"
                    classification = "unexpected_content_type"
                    error = (
                        f"Expected content type {expected_content_type!r}, "
                        f"received {actual_content_type or 'missing'}"
                    )

            if (
                target.expected_image_format == "avif"
                and code < 400
                and state == "up"
                and not _is_avif_payload(bytes(body))
            ):
                state = "degraded"
                classification = "unexpected_image_format"
                error = "Expected an ISO BMFF AVIF payload with an avif/avis file-type brand"

            retry_after = _parse_retry_after(response.headers.get("retry-after"))
            rate_limit_body: dict[str, Any] = {}
            if code == 429 and not body_truncated:
                try:
                    parsed_rate_limit_body = json.loads(bytes(body))
                    if isinstance(parsed_rate_limit_body, dict):
                        rate_limit_body = parsed_rate_limit_body
                except (ValueError, json.JSONDecodeError):
                    pass

            # Discord documents Retry-After as the preferred signal, with
            # retry_after (seconds, possibly fractional) as the JSON fallback.
            if retry_after is None:
                retry_after = _parse_retry_after(
                    str(rate_limit_body.get("retry_after"))
                    if isinstance(rate_limit_body.get("retry_after"), (int, float, str))
                    and not isinstance(rate_limit_body.get("retry_after"), bool)
                    else None
                )

            global_header = (response.headers.get("x-ratelimit-global") or "").strip().casefold()
            if global_header in {"true", "1"}:
                rate_limit_global: bool | None = True
            elif global_header in {"false", "0"}:
                rate_limit_global = False
            else:
                body_global = rate_limit_body.get("global")
                rate_limit_global = body_global if isinstance(body_global, bool) else None

            rate_limit = {
                "limit": response.headers.get("x-ratelimit-limit"),
                "remaining": response.headers.get("x-ratelimit-remaining"),
                "reset_epoch": _parse_nonnegative_float(response.headers.get("x-ratelimit-reset")),
                "reset_after_seconds": _parse_nonnegative_float(
                    response.headers.get("x-ratelimit-reset-after")
                ),
                "bucket": response.headers.get("x-ratelimit-bucket"),
                "scope": response.headers.get("x-ratelimit-scope"),
                "global": rate_limit_global,
            }
            safe_headers = {
                "server": response.headers.get("server"),
                "cf_ray": response.headers.get("cf-ray"),
                "request_id": response.headers.get("x-request-id"),
                "rate_limit_remaining": response.headers.get("x-ratelimit-remaining"),
                "retry_after": response.headers.get("retry-after"),
            }
            probe = {
                "id": target.id,
                "error_type": None,
                "label": target.label,
                "category": target.category,
                "url": target.url,
                "host": host,
                "status": state,
                "http_classification": classification,
                "http_status": code,
                "latency_ms": elapsed_ms,
                "request_latency_ms": elapsed_ms,
                "ttfb_ms": ttfb_ms,
                "download_ms": download_ms,
                "tcp_connect": tcp_connect,
                "dns": {
                    "addresses": addresses,
                    "latency_ms": dns_ms,
                    "error": dns_error,
                },
                "tls": _tls_metadata(response),
                "redirect_chain": [
                    {"status": item.status_code, "host": item.url.host}
                    for item in response.history
                ],
                "final_url": str(response.url),
                "content_type": response.headers.get("content-type"),
                "headers": {key: value for key, value in safe_headers.items() if value is not None},
                "retry_after_seconds": retry_after,
                "rate_limit": rate_limit,
                "rate_limit_remaining": response.headers.get("x-ratelimit-remaining"),
                "bytes_received": len(body),
                "body_truncated": body_truncated,
                "error": error,
            }

        logger.info(
            "Probe %s: %s HTTP %s in %.2f ms (TTFB %.2f ms, TCP %.2f ms, %d bytes%s)",
            target.id,
            state,
            code,
            elapsed_ms,
            ttfb_ms or 0.0,
            tcp_connect.get("avg_ms") or 0.0,
            len(body),
            ", body truncated" if body_truncated else "",
        )
        return probe, payload
    except (httpx.HTTPError, OSError, ValueError) as exc:
        elapsed_ms = round((time.perf_counter() - request_started) * 1000, 2)
        message = (
            _transport_error_message(exc)
            if isinstance(exc, (httpx.HTTPError, OSError, ssl.SSLError))
            else f"{type(exc).__name__}: {str(exc)[:300]}"
        )
        probe = {
            "id": target.id,
            "error_type": type(exc).__name__,
            "label": target.label,
            "category": target.category,
            "url": target.url,
            "host": host,
            "status": "down",
            "http_classification": "transport_error",
            "http_status": None,
            "latency_ms": elapsed_ms,
            "request_latency_ms": elapsed_ms,
            "ttfb_ms": ttfb_ms,
            "download_ms": download_ms,
            "tcp_connect": tcp_connect,
            "dns": {
                "addresses": addresses,
                "latency_ms": dns_ms,
                "error": dns_error,
            },
            "tls": {},
            "redirect_chain": [],
            "final_url": None,
            "content_type": None,
            "headers": {},
            "retry_after_seconds": None,
            "rate_limit": {},
            "rate_limit_remaining": None,
            "bytes_received": len(body),
            "body_truncated": body_truncated,
            "error": message,
        }
        logger.warning("Probe %s failed after %.2f ms: %s", target.id, elapsed_ms, message)
        return probe, None


def _probe_http(
    client: httpx.Client,
    target: HttpTarget,
    resolver: Callable[[str], tuple[list[str], float, str | None]],
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Retry a safe GET once when response reading times out, without reusing partial bytes."""
    started = time.perf_counter()
    attempts = 0
    while True:
        attempts += 1
        probe, payload = _probe_http_once(client, target, resolver)
        probe["request_attempts"] = attempts
        probe["total_elapsed_ms"] = round((time.perf_counter() - started) * 1000, 2)
        retryable_read_failure = probe.get("error_type") in {"ReadTimeout", "ReadError"}
        if not retryable_read_failure or attempts > target.read_retries:
            return probe, payload
        logger.info(
            "Retrying %s after a transient response-read failure (%d/%d)",
            target.id,
            attempts,
            target.read_retries,
        )
        time.sleep(min(0.25 * attempts, 1.0))


def _compact_status_record(record: dict[str, Any]) -> dict[str, Any]:
    raw_updates = record.get("incident_updates") or []
    recent_updates = []
    if isinstance(raw_updates, list):
        for update in raw_updates[-5:]:
            if not isinstance(update, dict):
                continue
            body = update.get("body")
            recent_updates.append(
                {
                    "id": str(update.get("id") or ""),
                    "status": str(update.get("status") or "unknown"),
                    "created_at": update.get("created_at"),
                    "updated_at": update.get("updated_at"),
                    "body": str(body)[:1_000] if body is not None else None,
                }
            )
    return {
        "id": str(record.get("id") or ""),
        "name": str(record.get("name") or "Untitled"),
        "status": str(record.get("status") or "unknown"),
        "impact": str(record.get("impact") or "none"),
        "created_at": record.get("created_at"),
        "updated_at": record.get("updated_at"),
        "resolved_at": record.get("resolved_at"),
        "shortlink": record.get("shortlink"),
        "scheduled_for": record.get("scheduled_for"),
        "scheduled_until": record.get("scheduled_until"),
        "updates_count": len(raw_updates) if isinstance(raw_updates, list) else 0,
        "recent_updates": recent_updates,
    }


def parse_status_history(payload: dict[str, Any], collection: str) -> list[dict[str, Any]]:
    """Validate and normalize a documented Statuspage history endpoint response."""
    if not isinstance(payload, dict) or not isinstance(payload.get("page"), dict):
        raise ValueError("Statuspage history response is missing page metadata")
    records = payload.get(collection)
    if not isinstance(records, list):
        raise ValueError(f"Statuspage history response is missing {collection}")
    normalized = [
        _compact_status_record(record)
        for record in records
        if isinstance(record, dict) and record.get("id")
    ]
    return normalized


def parse_status_summary(payload: dict[str, Any]) -> dict[str, Any]:
    """Normalize Statuspage summary data, including nested groups such as Voice."""
    if not isinstance(payload, dict):
        raise ValueError("Statuspage payload must be a JSON object")
    page = payload.get("page")
    status = payload.get("status")
    raw_components = payload.get("components")
    if not isinstance(page, dict) or not isinstance(status, dict):
        raise ValueError("Statuspage payload is missing page or status metadata")
    if not isinstance(raw_components, list):
        raise ValueError("Statuspage payload is missing the components array")

    group_by_id = {
        str(item.get("id")): item
        for item in raw_components
        if isinstance(item, dict) and item.get("id") and item.get("group") is True
    }
    groups: list[dict[str, Any]] = []
    components: list[dict[str, Any]] = []
    for item in raw_components:
        if not isinstance(item, dict):
            continue
        component_id = str(item.get("id") or "")
        name = str(item.get("name") or component_id or "Unknown")
        state = str(item.get("status") or "unknown")
        if item.get("group") is True:
            groups.append(
                {
                    "id": component_id,
                    "name": name,
                    "status": state,
                    "components": list(item.get("components") or []),
                }
            )
            continue
        parent = group_by_id.get(str(item.get("group_id") or ""))
        group_name = str(parent.get("name")) if parent else None
        scope = "region" if (group_name or "").casefold() == VOICE_GROUP_NAME else "service"
        components.append(
            {
                "id": component_id,
                "name": name,
                "status": state,
                "group_name": group_name,
                "scope": scope,
                "description": item.get("description"),
                "updated_at": item.get("updated_at"),
                "showcase": bool(item.get("showcase", False)),
            }
        )

    def compact_records(name: str) -> list[dict[str, Any]]:
        records = payload.get(name) or []
        if not isinstance(records, list):
            return []
        return [
            _compact_status_record(record)
            for record in records
            if isinstance(record, dict) and record.get("id")
        ]


    counts: dict[str, int] = {}
    for component in components:
        counts[component["status"]] = counts.get(component["status"], 0) + 1

    return {
        "page_name": str(page.get("name") or "Discord"),
        "page_url": str(page.get("url") or "https://discordstatus.com"),
        "page_updated_at": page.get("updated_at"),
        "status": {
            "indicator": str(status.get("indicator") or "unknown"),
            "description": str(status.get("description") or "Status unavailable"),
        },
        "groups": groups,
        "components": components,
        "services": [item for item in components if item["scope"] == "service"],
        "regions": [item for item in components if item["scope"] == "region"],
        "component_counts": {
            "total": len(components),
            "by_status": counts,
            "regions": sum(1 for item in components if item["scope"] == "region"),
        },
        "incidents": compact_records("incidents"),
        "scheduled_maintenances": compact_records("scheduled_maintenances"),
    }


def _gateway_uri(gateway_url: str) -> str:
    parts = urlsplit(gateway_url)
    host = (parts.hostname or "").casefold()
    if (
        parts.scheme != "wss"
        or parts.username is not None
        or parts.password is not None
        or parts.port not in (None, 443)
        or not (host == "discord.gg" or host.endswith(".discord.gg"))
    ):
        raise ValueError("Get Gateway returned a WSS host outside the official discord.gg domain")
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    query.update({"v": "10", "encoding": "json"})
    return urlunsplit((parts.scheme, parts.netloc, parts.path or "/", urlencode(query), parts.fragment))


def _default_websocket_connect(uri: str, **kwargs: Any) -> Any:
    from websockets.sync.client import connect

    kwargs.setdefault("ssl", _create_verified_ssl_context())
    kwargs.setdefault("proxy", True)
    return connect(uri, **kwargs)


def _is_retryable_gateway_connect_error(exc: BaseException) -> bool:
    """Recognize transient DNS/socket/TLS setup failures, including wrapped errors.

    Certificate-verification failures and permanent DNS errors are deliberately
    excluded. A small retry budget is safe because the WebSocket handshake has
    not yet completed and no Gateway Identify/authentication frame is sent.
    """
    if _is_certificate_verification_error(exc):
        return False
    if _is_dns_resolution_error(exc):
        return _is_retryable_dns_error(exc)

    handshake_timeout_markers = (
        "handshake operation timed out",
        "tls handshake timed out",
        "ssl handshake timed out",
        "timed out during opening handshake",
        "connection timed out",
        "connect timed out",
        "operation timed out",
    )
    for item in _exception_chain(exc):
        if isinstance(item, (TimeoutError, socket.timeout, httpx.ConnectTimeout)):
            return True
        message = str(item).casefold()
        if isinstance(item, ssl.SSLError) and "timed out" in message:
            return True
        if isinstance(item, OSError):
            if getattr(item, "errno", None) == errno.ETIMEDOUT:
                return True
            if getattr(item, "winerror", None) == 10060:
                return True
            if any(marker in message for marker in handshake_timeout_markers):
                return True
    return False


def _probe_gateway(
    gateway_url: str | None,
    resolver: Callable[[str], tuple[list[str], float, str | None]],
    websocket_connect: Callable[..., Any],
) -> dict[str, Any]:
    empty_tcp = {
        "status": "unknown",
        "transport": "direct_tcp_connect",
        "host": None,
        "port": 443,
        "attempts": 0,
        "successes": 0,
        "packet_loss_pct": None,
        "samples_ms": [],
        "avg_ms": None,
        "error": "Gateway host was not resolved",
    }
    if not gateway_url:
        return {
            "id": "discord-gateway",
            "label": "Discord Gateway WebSocket",
            "category": "gateway",
            "status": "unknown",
            "host": None,
            "latency_ms": None,
            "connect_ms": None,
            "hello_wait_ms": None,
            "probe_duration_ms": 0.0,
            "tcp_connect": empty_tcp,
            "dns": {"addresses": [], "latency_ms": None, "error": "Get Gateway URL unavailable"},
            "hello_received": False,
            "heartbeat_interval_ms": None,
            "ping_rtt_ms": None,
            "ping_error": None,
            "error": "Gateway probe skipped because the REST API did not return a URL",
        }

    probe_started = time.perf_counter()
    connection: Any = None
    host: str | None = None
    addresses: list[str] = []
    dns_ms: float | None = None
    dns_error: str | None = None
    tcp_connect = empty_tcp
    connect_ms: float | None = None
    hello_wait_ms: float | None = None
    connect_attempts = 0
    try:
        uri = _gateway_uri(gateway_url)
        host = urlsplit(uri).hostname or ""
        addresses, dns_ms, dns_error = resolver(host)
        if addresses:
            tcp_connect = probe_tcp_connect(
                host,
                addresses=addresses,
                port=443,
                samples=3,
                timeout=1.5,
            )
        else:
            tcp_connect = {
                **empty_tcp,
                "host": host,
                "error": dns_error or "No Gateway address was resolved",
            }

        connect_started = time.perf_counter()
        try:
            for attempt in range(2):
                connect_attempts = attempt + 1
                try:
                    connection = websocket_connect(
                        uri,
                        open_timeout=12,
                        close_timeout=2,
                        max_size=1_048_576,
                        compression=None,
                    )
                    break
                except Exception as exc:
                    # Retry only transient socket / TLS-handshake timeouts. Never
                    # retry certificate validation failures or protocol rejections.
                    if attempt >= 1 or not _is_retryable_gateway_connect_error(exc):
                        raise
                    logger.info(
                        "Retrying Gateway WebSocket connection after transient setup failure (%d/2): %s",
                        connect_attempts,
                        _transport_error_message(exc, transport="websocket"),
                    )
                    time.sleep(0.5)
        finally:
            connect_ms = round((time.perf_counter() - connect_started) * 1000, 2)

        hello_started = time.perf_counter()
        try:
            raw_message = connection.recv(timeout=10)
        finally:
            hello_wait_ms = round((time.perf_counter() - hello_started) * 1000, 2)
        if isinstance(raw_message, bytes):
            raw_message = raw_message.decode("utf-8")
        message = json.loads(raw_message)
        if not isinstance(message, dict) or message.get("op") != 10:
            raise ValueError("Gateway did not send the documented Hello event (opcode 10)")
        data = message.get("d")
        heartbeat = data.get("heartbeat_interval") if isinstance(data, dict) else None
        if not isinstance(heartbeat, (int, float)) or heartbeat <= 0:
            raise ValueError("Gateway Hello event did not contain a valid heartbeat_interval")

        # Keep the application-level control-frame RTT independent from the
        # transport handshake and the time needed to receive the Hello frame.
        ping_rtt_ms: float | None = None
        ping_error: str | None = None
        try:
            ping_started = time.perf_counter()
            ping_waiter = connection.ping()
            ping_completed = ping_waiter.wait(timeout=3)
            if ping_completed:
                ping_rtt_ms = round((time.perf_counter() - ping_started) * 1000, 2)
            else:
                ping_error = "Gateway Ping/Pong did not complete within 3 seconds"
        except Exception as exc:
            ping_error = str(exc)[:300]

        hello_latency_ms = round((connect_ms or 0.0) + (hello_wait_ms or 0.0), 2)
        probe_duration_ms = round((time.perf_counter() - probe_started) * 1000, 2)
        result = {
            "id": "discord-gateway",
            "label": "Discord Gateway WebSocket",
            "category": "gateway",
            "status": "up",
            "host": host,
            "latency_ms": hello_latency_ms,
            "connect_ms": connect_ms,
            "connect_attempts": connect_attempts,
            "hello_wait_ms": hello_wait_ms,
            "probe_duration_ms": probe_duration_ms,
            "tcp_connect": tcp_connect,
            "dns": {"addresses": addresses, "latency_ms": dns_ms, "error": dns_error},
            "hello_received": True,
            "heartbeat_interval_ms": int(heartbeat),
            "ping_rtt_ms": ping_rtt_ms,
            "ping_error": ping_error,
            "error": None,
        }
        logger.info(
            "Gateway WebSocket: up; connect %.2f ms + Hello wait %.2f ms = %.2f ms; Ping/Pong %.2f ms",
            connect_ms,
            hello_wait_ms,
            hello_latency_ms,
            ping_rtt_ms if ping_rtt_ms is not None else -1.0,
        )
        return result
    except Exception as exc:
        probe_duration_ms = round((time.perf_counter() - probe_started) * 1000, 2)
        message = (
            _transport_error_message(exc, transport="websocket")
            if isinstance(exc, (httpx.HTTPError, OSError, ssl.SSLError))
            else f"{type(exc).__name__}: {str(exc)[:300]}"
        )
        hello_latency_ms = (
            round((connect_ms or 0.0) + (hello_wait_ms or 0.0), 2)
            if connect_ms is not None
            else None
        )
        logger.warning(
            "Gateway WebSocket probe failed after %.2f ms (%d connection attempt(s)): %s",
            probe_duration_ms,
            connect_attempts,
            message,
        )
        # Only resolve a host after _gateway_uri has validated the official domain.
        return {
            "id": "discord-gateway",
            "label": "Discord Gateway WebSocket",
            "category": "gateway",
            "status": "down",
            "host": host,
            "latency_ms": hello_latency_ms,
            "connect_ms": connect_ms,
            "connect_attempts": connect_attempts,
            "hello_wait_ms": hello_wait_ms,
            "probe_duration_ms": probe_duration_ms,
            "tcp_connect": tcp_connect,
            "dns": {"addresses": addresses, "latency_ms": dns_ms, "error": dns_error},
            "hello_received": False,
            "heartbeat_interval_ms": None,
            "ping_rtt_ms": None,
            "ping_error": None,
            "error": message,
        }
    finally:
        if connection is not None:
            try:
                connection.close(code=1000, reason="Discord API Trace health check complete")
            except Exception:
                logger.debug("Gateway probe connection close raised an exception", exc_info=True)



def _status_snapshot(status_page: dict[str, Any] | None) -> dict[str, Any]:
    if not status_page:
        return {}
    return {
        "indicator": status_page["status"]["indicator"],
        "description": status_page["status"]["description"],
        "groups": [
            {"id": item["id"], "name": item["name"], "status": item["status"]}
            for item in status_page["groups"]
        ],
        "components": [
            {
                "id": item["id"],
                "name": item["name"],
                "status": item["status"],
                "group_name": item["group_name"],
                "scope": item["scope"],
            }
            for item in status_page["components"]
        ],
        "incidents": status_page["incidents"],
        "scheduled_maintenances": status_page["scheduled_maintenances"],
    }


def _add_event(
    state: dict[str, Any],
    events: list[dict[str, Any]],
    *,
    event_type: str,
    event_id: str,
    title: str,
    source_label: str,
    timestamp: str,
    impact: str = "review",
    **details: Any,
) -> None:
    event = {
        "id": f"{event_type}:{event_id}:{timestamp}",
        "type": event_type,
        "source_id": "discord-live-telemetry",
        "source_label": source_label,
        "title": title,
        "impact": impact,
        "detected_at": timestamp,
        **details,
    }
    events.append(event)
    state["events"].insert(0, event)


def _detect_status_events(
    state: dict[str, Any],
    status_page: dict[str, Any] | None,
    timestamp: str,
    events: list[dict[str, Any]],
) -> None:
    if not status_page:
        return
    current = _status_snapshot(status_page)
    previous = state.get("status_page_snapshot") or {}
    if previous:
        old_indicator = previous.get("indicator")
        new_indicator = current.get("indicator")
        if old_indicator != new_indicator:
            _add_event(
                state,
                events,
                event_type="status_rollup_change",
                event_id="discord-status-rollup",
                title=f"Discord official status changed: {old_indicator} → {new_indicator}",
                source_label="Discord Official Status",
                timestamp=timestamp,
                impact="outage" if new_indicator in ("major", "critical") else "review",
                previous=old_indicator,
                current=new_indicator,
                url="https://discordstatus.com/",
            )

        old_groups = {str(item.get("id")): item for item in previous.get("groups", [])}
        current_groups = {item["id"]: item for item in current["groups"]}
        for group_id, item in current_groups.items():
            old = old_groups.get(group_id)
            if old is None:
                _add_event(
                    state,
                    events,
                    event_type="status_group_added",
                    event_id=group_id,
                    title=f"Discord status group added: {item['name']}",
                    source_label="Discord Official Status",
                    timestamp=timestamp,
                    group=item,
                    url="https://discordstatus.com/",
                )
            elif old.get("status") != item["status"]:
                _add_event(
                    state,
                    events,
                    event_type="status_group_change",
                    event_id=group_id,
                    title=f"{item['name']} group status changed: {old.get('status')} → {item['status']}",
                    source_label="Discord Official Status",
                    timestamp=timestamp,
                    impact="outage" if item["status"] in ("partial_outage", "major_outage") else "review",
                    group=item,
                    previous=old.get("status"),
                    current=item["status"],
                    url="https://discordstatus.com/",
                )
        for group_id, item in old_groups.items():
            if group_id not in current_groups:
                _add_event(
                    state,
                    events,
                    event_type="status_group_removed",
                    event_id=group_id,
                    title=f"Discord status group no longer listed: {item.get('name')}",
                    source_label="Discord Official Status",
                    timestamp=timestamp,
                    group=item,
                    url="https://discordstatus.com/",
                )

        old_components = {str(item.get("id")): item for item in previous.get("components", [])}
        current_components = {item["id"]: item for item in current["components"]}
        for component_id, item in current_components.items():
            old = old_components.get(component_id)
            if old is None:
                _add_event(
                    state,
                    events,
                    event_type="status_component_added",
                    event_id=component_id,
                    title=f"Discord status component added: {item['name']}",
                    source_label="Discord Official Status",
                    timestamp=timestamp,
                    component=item,
                    url="https://discordstatus.com/",
                )
            elif old.get("status") != item["status"]:
                _add_event(
                    state,
                    events,
                    event_type="status_component_change",
                    event_id=component_id,
                    title=f"{item['name']} status changed: {old.get('status')} → {item['status']}",
                    source_label="Discord Official Status",
                    timestamp=timestamp,
                    impact="outage" if item["status"] in ("partial_outage", "major_outage") else "review",
                    component=item,
                    previous=old.get("status"),
                    current=item["status"],
                    url="https://discordstatus.com/",
                )
        for component_id, item in old_components.items():
            if component_id not in current_components:
                _add_event(
                    state,
                    events,
                    event_type="status_component_removed",
                    event_id=component_id,
                    title=f"Discord status component no longer listed: {item.get('name')}",
                    source_label="Discord Official Status",
                    timestamp=timestamp,
                    component=item,
                    url="https://discordstatus.com/",
                )

        for collection, event_type, label in (
            ("incidents", "status_incident", "incident"),
            ("scheduled_maintenances", "status_maintenance", "scheduled maintenance"),
        ):
            old_records = {str(item.get("id")): item for item in previous.get(collection, [])}
            for item in current.get(collection, []):
                old = old_records.get(item["id"])
                if old is None or (
                    old.get("status") != item.get("status")
                    or old.get("updated_at") != item.get("updated_at")
                ):
                    action = "published" if old is None else "updated"
                    _add_event(
                        state,
                        events,
                        event_type=event_type,
                        event_id=item["id"],
                        title=f"Discord {label} {action}: {item['name']} ({item['status']})",
                        source_label="Discord Official Status",
                        timestamp=timestamp,
                        impact=item.get("impact", "review"),
                        record=item,
                        url=item.get("shortlink") or "https://discordstatus.com/",
                    )
            current_ids = {item["id"] for item in current.get(collection, [])}
            history_records = (
                state.get("status_incident_history", [])
                if collection == "incidents"
                else state.get("status_maintenance_history", [])
            )
            history_by_id = {
                str(item.get("id")): item
                for item in history_records
                if isinstance(item, dict)
            }
            for previous_id, previous_item in old_records.items():
                if previous_id not in current_ids:
                    historical = history_by_id.get(previous_id, {})
                    if historical.get("status") in ("resolved", "postmortem", "completed"):
                        continue
                    _add_event(
                        state,
                        events,
                        event_type=event_type,
                        event_id=previous_id,
                        title=f"Discord {label} no longer listed: {previous_item['name']}",
                        source_label="Discord Official Status",
                        timestamp=timestamp,
                        impact="recovered" if collection == "incidents" else "review",
                        record={**previous_item, "status": "no_longer_listed"},
                        url=previous_item.get("shortlink") or "https://discordstatus.com/",
                    )
    state["status_page_snapshot"] = current


def _detect_probe_events(
    state: dict[str, Any],
    probes: list[dict[str, Any]],
    timestamp: str,
    events: list[dict[str, Any]],
) -> None:
    previous = {
        str(item.get("id")): item
        for item in (state.get("telemetry_latest") or {}).get("probes", [])
        if isinstance(item, dict)
    }
    for probe in probes:
        # A cached Get Gateway URL is not a new REST health sample and must
        # not generate false transitions from "up" to "cached".
        if probe.get("status") == "cached":
            continue
        old = previous.get(probe["id"])
        if old and old.get("status") != "cached" and old.get("status") != probe.get("status"):
            status = probe.get("status")
            is_history_source = probe.get("category") == "status-history"
            _add_event(
                state,
                events,
                event_type=(
                    "status_history_source_change"
                    if is_history_source else "service_probe_change"
                ),
                event_id=probe["id"],
                title=f"{probe['label']} changed: {old.get('status')} → {status}",
                source_label=(
                    "Discord Statuspage History API"
                    if is_history_source else "Discord Live Network Telemetry"
                ),
                timestamp=timestamp,
                impact=(
                    "review" if is_history_source and status in ("down", "degraded")
                    else "outage" if status == "down"
                    else "recovered"
                ),
                probe_id=probe["id"],
                previous=old.get("status"),
                current=status,
                url=probe.get("url"),
            )


def _overall_status(probes: list[dict[str, Any]], status_page: dict[str, Any] | None) -> str:
    # Historical feeds enrich the timeline; they are not user-facing service paths.
    health_probes = [
        item for item in probes
        if item.get("category") != "status-history"
    ]
    essential_ids = {"discord-web", "discord-api", "discord-gateway"}
    essential_down = any(
        item.get("id") in essential_ids and item.get("status") == "down"
        for item in health_probes
    )
    all_down = bool(health_probes) and all(
        item.get("status") == "down" for item in health_probes
    )
    indicator = (
        status_page.get("status", {}).get("indicator", "unknown")
        if status_page
        else "unknown"
    )
    component_statuses = {
        str(item.get("status", "unknown"))
        for item in (
            (status_page or {}).get("components", [])
            + (status_page or {}).get("groups", [])
        )
        if isinstance(item, dict)
    }
    critical_component = bool(component_statuses & {"major_outage"})
    degraded_component = bool(
        component_statuses
        & {"unknown", "degraded_performance", "partial_outage", "under_maintenance"}
    )
    if (
        essential_down
        or all_down
        or indicator in ("major", "critical")
        or critical_component
    ):
        return "outage"
    if (
        any(item.get("status") in ("down", "degraded") for item in health_probes)
        or indicator in ("minor", "maintenance")
        or degraded_component
    ):
        return "degraded"
    if not status_page or indicator == "unknown":
        return "unknown"
    if health_probes:
        return "operational"
    return "unknown"


def _status_history_due(state: dict[str, Any], now: datetime | None = None) -> bool:
    last_success = state.get("status_history_last_fetched_at")
    last_attempt = state.get("status_history_last_attempt_at")
    current = now or datetime.now(timezone.utc)

    def parse_timestamp(value: Any) -> datetime | None:
        if not value:
            return None
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            return None

    success_time = parse_timestamp(last_success)
    attempt_time = parse_timestamp(last_attempt)
    if attempt_time and (success_time is None or attempt_time > success_time):
        return (current - attempt_time).total_seconds() >= STATUS_HISTORY_RETRY_SECONDS
    if success_time is None:
        return True
    return (current - success_time).total_seconds() >= STATUS_HISTORY_REFRESH_SECONDS


def _detect_status_history_events(
    state: dict[str, Any],
    incidents: list[dict[str, Any]],
    maintenances: list[dict[str, Any]],
    status_page: dict[str, Any] | None,
    timestamp: str,
    events: list[dict[str, Any]],
) -> None:
    # The summary feed covers active items. This deeper feed is used to catch
    # resolved incidents and completed maintenance published between samples.
    if not state.get("status_history_last_fetched_at"):
        return
    active_incidents = {
        str(item.get("id"))
        for item in (status_page or {}).get("incidents", [])
    }
    active_maintenances = {
        str(item.get("id"))
        for item in (status_page or {}).get("scheduled_maintenances", [])
    }
    for collection, records, active_ids, event_type, label in (
        (
            "status_incident_history",
            incidents,
            active_incidents,
            "status_incident_history",
            "incident",
        ),
        (
            "status_maintenance_history",
            maintenances,
            active_maintenances,
            "status_maintenance_history",
            "scheduled maintenance",
        ),
    ):
        old_records = {
            str(item.get("id")): item
            for item in state.get(collection, [])
            if isinstance(item, dict) and item.get("id")
        }
        for item in records:
            record_id = str(item.get("id") or "")
            if not record_id or record_id in active_ids:
                continue
            old = old_records.get(record_id)
            if old is None:
                action = "recorded"
                changed = True
            else:
                changed = (
                    old.get("status") != item.get("status")
                    or old.get("updated_at") != item.get("updated_at")
                )
                action = "updated"
            if not changed:
                continue
            _add_event(
                state,
                events,
                event_type=event_type,
                event_id=record_id,
                title=f"Discord {label} history {action}: {item['name']} ({item['status']})",
                source_label="Discord Official Status History",
                timestamp=timestamp,
                impact=(
                    "recovered"
                    if item.get("status") in ("resolved", "completed", "postmortem")
                    else item.get("impact", "review")
                ),
                record=item,
                url=item.get("shortlink") or "https://discordstatus.com/",
            )


def collect_telemetry(
    data_dir: str | Path,
    *,
    http_client: httpx.Client | None = None,
    websocket_connect: Callable[..., Any] | None = None,
    resolver: Callable[[str], tuple[list[str], float, str | None]] = resolve_host,
) -> dict[str, Any]:
    """Probe public Discord services, status components, and the Gateway handshake."""
    owns_client = http_client is None
    client = http_client or create_http_client()
    connect_ws = websocket_connect or _default_websocket_connect
    store = StateStore(Path(data_dir) / "state.json")
    try:
        state = store.load()
    except Exception:
        if owns_client:
            client.close()
        raise

    timestamp = utc_now()
    events: list[dict[str, Any]] = []
    try:
        # Discord recommends caching the Get Gateway URL and refreshing only
        # when a WebSocket connection using the cached URL cannot be established.
        cached_gateway_url = state.get("gateway_url")
        use_cached_gateway = isinstance(cached_gateway_url, str) and bool(cached_gateway_url)
        status_history_due = _status_history_due(state)
        history_target_ids = {
            "discord-status-incidents",
            "discord-status-maintenances",
        }
        targets = [
            target for target in HTTP_TARGETS
            if not (use_cached_gateway and target.id == "discord-api")
            and (status_history_due or target.id not in history_target_ids)
        ]
        with ThreadPoolExecutor(
            max_workers=min(max(1, len(targets)), 10),
            thread_name_prefix="discord-probe",
        ) as pool:
            futures = [
                pool.submit(_probe_http, client, target, resolver)
                for target in targets
            ]
            completed = [future.result() for future in futures]

        result_by_id = {
            target.id: (probe, payload)
            for target, (probe, payload) in zip(targets, completed)
        }
        api_probe: dict[str, Any] | None = None
        api_payload: dict[str, Any] | None = None
        if use_cached_gateway:
            api_probe = {
                "id": "discord-api",
                "label": "Discord REST API / Get Gateway",
                "category": "api",
                "url": GATEWAY_API_URL,
                "host": "discord.com",
                "status": "cached",
                "cached": True,
                "http_status": None,
                "latency_ms": None,
                "dns": {"addresses": [], "latency_ms": None, "error": None},
                "tls": {},
                "final_url": None,
                "content_type": "application/json",
                "bytes_received": 0,
                "last_fetched_at": state.get("gateway_url_fetched_at"),
                "error": None,
            }
        else:
            api_probe, api_payload = result_by_id.get("discord-api", (None, None))
            candidate = api_payload.get("url") if isinstance(api_payload, dict) else None
            if isinstance(candidate, str):
                try:
                    _gateway_uri(candidate)
                    state["gateway_url"] = candidate
                    state["gateway_url_fetched_at"] = timestamp
                except ValueError as exc:
                    logger.warning("Get Gateway returned an invalid URL: %s", exc)

        probes: list[dict[str, Any]] = []
        payloads: dict[str, Any] = {}
        for target in HTTP_TARGETS:
            if target.id == "discord-api":
                if api_probe is not None:
                    probes.append(api_probe)
                if api_payload is not None:
                    payloads[target.id] = api_payload
                continue
            if target.id not in result_by_id:
                continue
            probe, payload = result_by_id[target.id]
            probes.append(probe)
            payloads[target.id] = payload

        gateway_url = (
            cached_gateway_url if use_cached_gateway else
            (api_payload.get("url") if isinstance(api_payload, dict) else None)
        )
        gateway_probe = _probe_gateway(gateway_url, resolver, connect_ws)

        # A failed connection using a cached URL is the one condition in which
        # Discord's Get Gateway endpoint should be queried again.
        if use_cached_gateway and gateway_probe.get("status") != "up":
            logger.info("Cached Gateway URL failed; refreshing it once via Get Gateway")
            refreshed_probe, refreshed_payload = _probe_http(
                client,
                next(target for target in HTTP_TARGETS if target.id == "discord-api"),
                resolver,
            )
            api_probe = refreshed_probe
            probes = [
                refreshed_probe if item.get("id") == "discord-api" else item
                for item in probes
            ]
            if isinstance(refreshed_payload, dict):
                candidate = refreshed_payload.get("url")
                if isinstance(candidate, str):
                    try:
                        _gateway_uri(candidate)
                        state["gateway_url"] = candidate
                        state["gateway_url_fetched_at"] = timestamp
                        gateway_probe = _probe_gateway(candidate, resolver, connect_ws)
                    except ValueError as exc:
                        logger.warning("Refreshed Gateway URL was invalid: %s", exc)

        probes.append(gateway_probe)

        status_payload = payloads.get("discord-status")
        status_page: dict[str, Any] | None = None
        if isinstance(status_payload, dict):
            try:
                status_page = parse_status_summary(status_payload)
            except ValueError as exc:
                logger.warning("Discord Statuspage parsing failed: %s", exc)

        status_history_error: str | None = None
        status_history_refreshed = False
        if status_history_due:
            state["status_history_last_attempt_at"] = timestamp
            incident_payload = payloads.get("discord-status-incidents")
            maintenance_payload = payloads.get("discord-status-maintenances")
            try:
                if not isinstance(incident_payload, dict) or not isinstance(maintenance_payload, dict):
                    raise ValueError("One or more Statuspage history feeds were unavailable")
                incidents = parse_status_history(incident_payload, "incidents")
                maintenances = parse_status_history(
                    maintenance_payload,
                    "scheduled_maintenances",
                )
                _detect_status_history_events(
                    state,
                    incidents,
                    maintenances,
                    status_page,
                    timestamp,
                    events,
                )
                state["status_incident_history"] = incidents
                state["status_maintenance_history"] = maintenances
                state["status_history_last_fetched_at"] = timestamp
                state["status_history_last_error"] = None
                status_history_refreshed = True
            except ValueError as exc:
                status_history_error = str(exc)
                state["status_history_last_error"] = status_history_error
                logger.warning("Discord Statuspage history refresh failed: %s", exc)

        status_history = {
            "cached": not status_history_refreshed,
            "refresh_due": status_history_due,
            "last_fetched_at": state.get("status_history_last_fetched_at"),
            "last_attempt_at": state.get("status_history_last_attempt_at"),
            "incidents": state.get("status_incident_history", []),
            "maintenances": state.get("status_maintenance_history", []),
            "error": status_history_error or state.get("status_history_last_error"),
        }

        overall = _overall_status(probes, status_page)
        _detect_probe_events(state, probes, timestamp, events)
        _detect_status_events(state, status_page, timestamp, events)

        initial_baseline = not bool(state.get("telemetry_latest"))
        result = {
            "version": __version__,
            "initial_baseline": initial_baseline,
            "timestamp": timestamp,
            "overall": overall,
            "vantage": "local",
            "connection": {
                "proxy": proxy_configuration_summary(),
                "official_status_page": "https://discordstatus.com/",
                "status_api": STATUS_SUMMARY_URL,
                "tls_certificate_verification": "required",
            },
            "probes": probes,
            "status_page": status_page,
            "status_history": status_history,
            "errors": [
                {
                    "id": item["id"],
                    "label": item["label"],
                    "category": item.get("category"),
                    "error": item.get("error") or item.get("dns", {}).get("error"),
                }
                for item in probes
                if item.get("status") in ("down", "degraded")
            ],
            "new_events": events,
        }

        history_sample = {
            "timestamp": timestamp,
            "overall": overall,
            "probes": [
                {
                    "id": item["id"],
                    "status": item["status"],
                    "latency_ms": item.get("latency_ms"),
                    "tcp_connect": item.get("tcp_connect"),
                    "ping_rtt_ms": item.get("ping_rtt_ms"),
                }
                for item in probes
                if item.get("category") != "status-history"
            ],
            "status_page": {
                "indicator": status_page["status"]["indicator"],
                "regions": [
                    {"id": item["id"], "name": item["name"], "status": item["status"]}
                    for item in status_page["regions"]
                ],
            } if status_page else None,
        }
        state["telemetry_latest"] = result
        state["telemetry_history"].append(history_sample)
        state["telemetry_history"] = state["telemetry_history"][-TELEMETRY_HISTORY_LIMIT:]
        state["last_telemetry_at"] = timestamp
        state["last_attempt_at"] = timestamp
        for item in probes:
            health_key = f"telemetry:{item['id']}"
            previous_health = state["source_health"].get(health_key, {})
            state["source_health"][health_key] = {
                "status": item["status"],
                "last_checked_at": previous_health.get("last_checked_at") if item["status"] == "cached" else timestamp,
                "last_success_at": (
                    previous_health.get("last_success_at")
                    if item["status"] == "cached"
                    else timestamp if item["status"] == "up"
                    else previous_health.get("last_success_at")
                ),
                "message": item.get("error") or (
                    "Using cached Gateway URL; refreshed only after a failed WebSocket connection."
                    if item["status"] == "cached" else ""
                ),
            }
        state["events"] = state["events"][:EVENT_HISTORY_LIMIT]
        store.save_merged(
            state,
            sections=(
                "gateway_url",
                "gateway_url_fetched_at",
                "telemetry_latest",
                "telemetry_history",
                "status_page_snapshot",
                "status_history_last_fetched_at",
                "status_history_last_attempt_at",
                "status_history_last_error",
                "status_incident_history",
                "status_maintenance_history",
                "last_telemetry_at",
                "last_attempt_at",
            ),
            source_health_prefixes=("telemetry:",),
        )

        logger.info(
            "Telemetry complete: %s; %d HTTP/WebSocket probes, %d official regions, %d new event(s)",
            overall,
            len(probes),
            len(status_page["regions"]) if status_page else 0,
            len(events),
        )
        return result
    finally:
        if owns_client:
            client.close()


def _percentile(values: list[float], percentile: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = max(0, math.ceil(percentile * len(ordered)) - 1)
    return round(ordered[index], 2)


def summarize_history(history: list[dict[str, Any]], hours: int = 24) -> dict[str, Any]:
    """Calculate sample availability and latency percentiles for recent local probes."""
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    selected: list[dict[str, Any]] = []
    for item in history:
        try:
            stamp = datetime.fromisoformat(str(item.get("timestamp", "")).replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            if stamp >= cutoff:
                selected.append(item)
        except (TypeError, ValueError):
            continue

    aggregate: dict[str, list[dict[str, Any]]] = {}
    for sample in selected:
        for probe in sample.get("probes", []):
            if (
                isinstance(probe, dict)
                and probe.get("id")
                and probe.get("status") != "cached"
            ):
                aggregate.setdefault(str(probe["id"]), []).append(probe)

    result: dict[str, Any] = {}
    for probe_id, samples in sorted(aggregate.items()):
        successful = [item for item in samples if item.get("status") == "up"]
        latencies = [
            float(item["latency_ms"])
            for item in successful
            if isinstance(item.get("latency_ms"), (int, float))
        ]
        tcp_latencies = [
            float((item.get("tcp_connect") or {})["avg_ms"])
            for item in samples
            if (item.get("tcp_connect") or {}).get("status") != "down"
            and isinstance((item.get("tcp_connect") or {}).get("avg_ms"), (int, float))
        ]
        gateway_pings = [
            float(item["ping_rtt_ms"])
            for item in samples
            if isinstance(item.get("ping_rtt_ms"), (int, float))
        ]
        tcp_loss = [
            float((item.get("tcp_connect") or {})["packet_loss_pct"])
            for item in samples
            if isinstance((item.get("tcp_connect") or {}).get("packet_loss_pct"), (int, float))
        ]
        result[probe_id] = {
            "samples": len(samples),
            "up_samples": len(successful),
            "availability_pct": round(len(successful) / len(samples) * 100, 2),
            "latency_ms_p50": _percentile(latencies, 0.50),
            "latency_ms_p95": _percentile(latencies, 0.95),
            "latency_ms_median": round(median(latencies), 2) if latencies else None,
            "tcp_connect_ms_p50": _percentile(tcp_latencies, 0.50),
            "tcp_connect_ms_p95": _percentile(tcp_latencies, 0.95),
            "tcp_connect_ms_avg": round(sum(tcp_latencies) / len(tcp_latencies), 2) if tcp_latencies else None,
            "tcp_packet_loss_pct_avg": round(sum(tcp_loss) / len(tcp_loss), 2) if tcp_loss else None,
            "ping_rtt_ms_p50": _percentile(gateway_pings, 0.50),
            "ping_rtt_ms_p95": _percentile(gateway_pings, 0.95),
            "ping_rtt_ms_avg": round(sum(gateway_pings) / len(gateway_pings), 2) if gateway_pings else None,
        }
    return result
