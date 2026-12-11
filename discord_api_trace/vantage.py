"""Authenticated multi-vantage telemetry uploads and local aggregation.

Remote agents measure public Discord edges from their own network paths. This
module transports those measurements to a collector; region labels are
agent-reported metadata and are never treated as verified geography.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import logging
import math
import os
import re
import secrets
import sqlite3
import threading
import time
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from statistics import mean, median
from typing import Any, Mapping
from urllib.parse import urlsplit

import httpx
from .tls import create_verified_ssl_context

logger = logging.getLogger("discord_api_trace.vantage")

API_PATH = "/api/v1/samples"
MAX_UPLOAD_BYTES = 64 * 1024
MAX_KEY_FILE_BYTES = 256 * 1024
MAX_KEY_COUNT = 1_000
MAX_AGENT_ID_LENGTH = 64
MAX_REGION_LENGTH = 64
MAX_SAMPLE_AGE_SECONDS = 15 * 60
MAX_FUTURE_SAMPLE_SECONDS = 120
AUTH_WINDOW_SECONDS = 90
REPLAY_TTL_SECONDS = 120
MAX_REPLAY_ENTRIES = 100_000
DEFAULT_MAX_SAMPLES = 500_000

_AGENT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_NONCE_RE = re.compile(r"^[A-Za-z0-9_-]{16,96}$")
_SIGNATURE_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_ALLOWED_TARGET_HOSTS = {
    "gateway": {"gateway.discord.gg"},
    "api": {"discord.com"},
    "web": {"discord.com"},
    "cdn": {"cdn.discordapp.com"},
    "media": {"media.discordapp.net"},
    "invites": {"discord.gg"},
    "status": {"discordstatus.com"},
    "docs": {"docs.discord.com"},
}


class AuthenticationError(ValueError):
    """Raised when an agent upload cannot be authenticated."""


class VantageUploadError(RuntimeError):
    """Raised when a remote sample cannot be delivered to its collector."""


def _validate_agent_id(value: str) -> str:
    if not isinstance(value, str) or not _AGENT_ID_RE.fullmatch(value):
        raise ValueError("node_id must be 1-64 safe ASCII letters, digits, dot, underscore or hyphen")
    return value


def _validate_secret(secret: str) -> str:
    if not isinstance(secret, str):
        raise ValueError("Each agent secret must contain at least 32 UTF-8 bytes")
    try:
        encoded = secret.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError("Agent secrets must be valid UTF-8 text") from exc
    if len(encoded) < 32:
        raise ValueError("Each agent secret must contain at least 32 UTF-8 bytes")
    return secret


def _validate_region(region: Any) -> str:
    if region is None or region == "":
        return "unspecified"
    if not isinstance(region, str):
        raise ValueError("region must be a string")
    normalized = region.strip()
    if not normalized or len(normalized) > MAX_REGION_LENGTH:
        raise ValueError("region must contain 1-64 printable characters")
    if any(not char.isprintable() for char in normalized):
        raise ValueError("region must contain printable Unicode characters only")
    return normalized


def _parse_aware_timestamp(value: Any) -> datetime:
    if not isinstance(value, str) or len(value) > 64:
        raise ValueError("sample timestamp must be an ISO-8601 string")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("sample timestamp must be valid ISO-8601") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("sample timestamp must include a timezone")
    return parsed.astimezone(timezone.utc)


def _auth_message(node_id: str, timestamp: str, nonce: str, body: bytes) -> bytes:
    """Bind the exact payload to the authenticated agent identity."""
    return (
        node_id.encode("ascii")
        + b"\n"
        + timestamp.encode("ascii")
        + b"\n"
        + nonce.encode("ascii")
        + b"\n"
        + body
    )


def make_auth_headers(
    node_id: str,
    secret: str,
    body: bytes,
    *,
    now: float | None = None,
    nonce: str | None = None,
) -> dict[str, str]:
    """Create per-node HMAC-SHA256 headers for an exact request body."""
    node = _validate_agent_id(node_id)
    key = _validate_secret(secret).encode("utf-8")
    if not isinstance(body, bytes) or len(body) > MAX_UPLOAD_BYTES:
        raise ValueError("request body must be bytes within the upload size limit")
    timestamp = str(int(time.time() if now is None else now))
    request_nonce = nonce or secrets.token_hex(16)
    if not _NONCE_RE.fullmatch(request_nonce):
        raise ValueError("nonce must contain 16-96 URL-safe characters")
    signed = _auth_message(node, timestamp, request_nonce, body)
    signature = hmac.new(key, signed, hashlib.sha256).hexdigest()
    return {
        "Content-Type": "application/json",
        "X-DAT-Node": node,
        "X-DAT-Timestamp": timestamp,
        "X-DAT-Nonce": request_nonce,
        "X-DAT-Signature": signature,
    }


class ReplayGuard:
    """Thread-safe bounded nonce cache for signed agent requests."""

    def __init__(
        self,
        *,
        ttl_seconds: int = REPLAY_TTL_SECONDS,
        max_entries: int = MAX_REPLAY_ENTRIES,
        clock: Any = time.time,
    ) -> None:
        if ttl_seconds < 1 or max_entries < 1:
            raise ValueError("replay guard limits must be positive")
        self.ttl_seconds = ttl_seconds
        self.max_entries = max_entries
        self.clock = clock
        self._lock = threading.Lock()
        self._nonces: dict[tuple[str, str], float] = {}

    def consume(self, node_id: str, nonce: str, *, now: float | None = None) -> bool:
        current = float(self.clock() if now is None else now)
        key = (node_id, nonce)
        with self._lock:
            expired = [item for item, expiry in self._nonces.items() if expiry <= current]
            for item in expired:
                self._nonces.pop(item, None)
            if key in self._nonces:
                return False
            if len(self._nonces) >= self.max_entries:
                oldest = min(self._nonces, key=self._nonces.get)
                self._nonces.pop(oldest, None)
            self._nonces[key] = current + self.ttl_seconds
            return True


def _get_header(headers: Mapping[str, Any], name: str) -> str | None:
    target = name.casefold()
    values = [
        str(value)
        for key, value in headers.items()
        if str(key).casefold() == target
    ]
    if len(values) > 1:
        raise AuthenticationError(f"duplicate authentication header: {name}")
    return values[0] if values else None


def verify_auth(
    keys: Mapping[str, str],
    headers: Mapping[str, Any],
    body: bytes,
    replay_guard: ReplayGuard,
    *,
    now: float | None = None,
) -> str:
    """Authenticate an upload, enforce clock freshness, and consume its nonce."""
    current = float(time.time() if now is None else now)
    node_id = _get_header(headers, "X-DAT-Node")
    timestamp_raw = _get_header(headers, "X-DAT-Timestamp")
    nonce = _get_header(headers, "X-DAT-Nonce")
    signature = _get_header(headers, "X-DAT-Signature")

    try:
        node = _validate_agent_id(node_id or "")
    except ValueError as exc:
        raise AuthenticationError("invalid agent identity") from exc
    if node not in keys:
        raise AuthenticationError("unknown agent identity")
    if timestamp_raw is None or not timestamp_raw.isascii() or not timestamp_raw.isdigit():
        raise AuthenticationError("missing or invalid authentication timestamp")
    timestamp = int(timestamp_raw)
    if abs(current - timestamp) > AUTH_WINDOW_SECONDS:
        raise AuthenticationError("authentication timestamp is outside the allowed freshness window")
    if nonce is None or not _NONCE_RE.fullmatch(nonce):
        raise AuthenticationError("missing or invalid replay nonce")
    if signature is None or not _SIGNATURE_RE.fullmatch(signature):
        raise AuthenticationError("missing or invalid HMAC signature")

    try:
        secret = _validate_secret(keys[node]).encode("utf-8")
    except ValueError as exc:
        raise AuthenticationError("agent key configuration is invalid") from exc
    signed = _auth_message(node, timestamp_raw, nonce, body)
    expected = hmac.new(secret, signed, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature.casefold()):
        raise AuthenticationError("HMAC signature did not match the request body")
    if not replay_guard.consume(node, nonce, now=current):
        raise AuthenticationError("replay detected: nonce was already used")
    return node


def load_agent_keys(path: Path | str) -> dict[str, str]:
    """Read the collector's node-id to secret mapping from a bounded JSON file."""
    key_path = Path(path).expanduser()
    try:
        if key_path.stat().st_size > MAX_KEY_FILE_BYTES:
            raise ValueError("agent key file exceeds the 256 KiB size limit")
        raw = key_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValueError(f"Cannot read agent key file: {exc}") from exc
    try:
        document = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Agent key file is not valid JSON: {exc}") from exc
    if not isinstance(document, dict) or not document:
        raise ValueError("Agent key file must contain a non-empty JSON object")
    if len(document) > MAX_KEY_COUNT:
        raise ValueError(f"Agent key file may contain at most {MAX_KEY_COUNT} nodes")

    keys: dict[str, str] = {}
    for raw_node, raw_secret in document.items():
        node = _validate_agent_id(raw_node)
        keys[node] = _validate_secret(raw_secret)
    if os.name != "nt":
        try:
            if key_path.stat().st_mode & 0o077:
                logger.warning("Agent key file permissions are broader than owner-only; use chmod 600")
        except OSError:
            pass
    if len(set(keys.values())) != len(keys):
        raise ValueError("Each agent must have a unique HMAC secret")
    return keys


def _validate_target_host(target: str, host: str) -> str:
    normalized = host.casefold().rstrip(".")
    allowed = _ALLOWED_TARGET_HOSTS.get(target)
    if not allowed or normalized not in allowed:
        raise ValueError("host does not match the allowed Discord target for this probe")
    return normalized


def normalize_upload(
    envelope: Any,
    *,
    authenticated_node_id: str,
    now: float | None = None,
) -> dict[str, Any]:
    """Validate and reduce an agent payload to safe, bounded telemetry fields."""
    node_id = _validate_agent_id(authenticated_node_id)
    if not isinstance(envelope, dict):
        raise ValueError("upload body must be a JSON object")
    payload_node = _validate_agent_id(envelope.get("node_id", ""))
    if payload_node != node_id:
        raise ValueError("payload node_id does not match the authenticated agent")
    sample = envelope.get("sample")
    if not isinstance(sample, dict):
        raise ValueError("sample must be a JSON object")

    target = sample.get("target")
    if not isinstance(target, str) or target not in _ALLOWED_TARGET_HOSTS:
        raise ValueError("sample target is not supported")
    host = sample.get("host")
    if not isinstance(host, str) or len(host) > 253:
        raise ValueError("sample host is invalid")
    host = _validate_target_host(target, host)

    transport = sample.get("transport")
    if not isinstance(transport, str) or transport not in {"icmp_echo", "direct_tcp_connect"}:
        raise ValueError("sample transport must be ICMP Echo or direct TCP connect")
    status = sample.get("status")
    if not isinstance(status, str) or status not in {"up", "down", "unknown"}:
        raise ValueError("sample status is invalid")

    timestamp = _parse_aware_timestamp(sample.get("timestamp"))
    current = float(time.time() if now is None else now)
    timestamp_delta = current - timestamp.timestamp()
    if timestamp_delta > MAX_SAMPLE_AGE_SECONDS or timestamp_delta < -MAX_FUTURE_SAMPLE_SECONDS:
        raise ValueError("sample timestamp is too old or too far in the future")

    rtt = sample.get("rtt_ms")
    if rtt is not None:
        if isinstance(rtt, bool) or not isinstance(rtt, (int, float)):
            raise ValueError("sample RTT must be a finite number or null")
        try:
            numeric_rtt = float(rtt)
        except (OverflowError, ValueError) as exc:
            raise ValueError("sample RTT must be a finite number or null") from exc
        if not math.isfinite(numeric_rtt) or not 0 <= numeric_rtt <= 120_000:
            raise ValueError("sample RTT must be between 0 and 120000 ms")
        rtt = round(numeric_rtt, 3)
    if status == "up" and rtt is None:
        raise ValueError("an up sample must include a measured RTT")

    address = sample.get("address")
    if address is not None:
        try:
            address = str(ipaddress.ip_address(str(address)))
        except ValueError as exc:
            raise ValueError("sample address must be a numeric IPv4 or IPv6 address") from exc

    packet_loss = sample.get("sample_packet_loss_pct")
    if packet_loss is None:
        packet_loss = sample.get("packet_loss_pct")
    if packet_loss is not None:
        if isinstance(packet_loss, bool) or not isinstance(packet_loss, (int, float)):
            raise ValueError("packet loss must be a finite percentage or null")
        try:
            numeric_loss = float(packet_loss)
        except (OverflowError, ValueError) as exc:
            raise ValueError("packet loss must be a finite percentage or null") from exc
        if not math.isfinite(numeric_loss) or not 0 <= numeric_loss <= 100:
            raise ValueError("packet loss must be between 0 and 100 percent")
        packet_loss = round(numeric_loss, 3)

    sequence = sample.get("sequence")
    if sequence is not None:
        if isinstance(sequence, bool) or not isinstance(sequence, int) or not 0 <= sequence <= 2**53:
            raise ValueError("sample sequence must be a non-negative integer")

    region = _validate_region(envelope.get("region"))
    requested_mode = sample.get("requested_mode")
    if requested_mode is not None and (
        not isinstance(requested_mode, str)
        or requested_mode not in {"auto", "icmp", "tcp"}
    ):
        raise ValueError("requested_mode must be auto, icmp or tcp")

    fallback_reason = sample.get("icmp_fallback_reason")
    if fallback_reason is not None:
        if not isinstance(fallback_reason, str):
            fallback_reason = str(fallback_reason)
        fallback_reason = "".join(
            character if character.isprintable() else " "
            for character in fallback_reason
        )
        fallback_reason = " ".join(fallback_reason.split())[:240]

    normalized_timestamp = timestamp.isoformat(timespec="milliseconds")
    return {
        "node_id": node_id,
        "region": region,
        "timestamp": normalized_timestamp,
        "sequence": sequence,
        "target": target,
        "host": host,
        "transport": transport,
        "status": status,
        "rtt_ms": rtt,
        "address": address,
        "packet_loss_pct": packet_loss,
        "requested_mode": requested_mode,
        "fallback_reason": fallback_reason,
    }


def validate_collector_url(collector_url: str) -> str:
    if not isinstance(collector_url, str) or not collector_url.strip():
        raise ValueError("collector URL is required")
    parts = urlsplit(collector_url.strip())
    if parts.username is not None or parts.password is not None or parts.query or parts.fragment:
        raise ValueError("collector URL must not contain credentials, query strings or fragments")
    if parts.path not in ("", "/"):
        raise ValueError("collector URL must be an origin without an application path")
    host = parts.hostname
    if not host:
        raise ValueError("collector URL must include a hostname")
    if parts.port is not None and not 1 <= parts.port <= 65535:
        raise ValueError("collector URL port is invalid")

    loopback = host.casefold() == "localhost"
    try:
        loopback = loopback or ipaddress.ip_address(host).is_loopback
    except ValueError:
        pass

    if parts.scheme != "https" and not (parts.scheme == "http" and loopback):
        raise ValueError("remote collectors require HTTPS; plain HTTP is allowed only on loopback")
    return collector_url.strip().rstrip("/") + API_PATH


def validate_agent_config(
    *,
    collector_url: str,
    node_id: str,
    region: str | None,
    secret: str,
    timeout: float = 5.0,
) -> None:
    """Validate all static agent settings before starting the measurement loop."""
    validate_collector_url(collector_url)
    _validate_agent_id(node_id)
    _validate_region(region)
    _validate_secret(secret)
    if not math.isfinite(timeout) or timeout <= 0 or timeout > 60:
        raise ValueError("upload timeout must be greater than 0 and at most 60 seconds")


def send_measurement(
    sample: Mapping[str, Any],
    *,
    collector_url: str,
    node_id: str,
    region: str | None,
    secret: str,
    timeout: float = 5.0,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Send one measured edge sample to an HTTPS collector with per-node HMAC."""

    endpoint = validate_collector_url(collector_url)
    node = _validate_agent_id(node_id)
    key = _validate_secret(secret)
    normalized_region = _validate_region(region)
    if not isinstance(sample, Mapping):
        raise ValueError("sample must be a mapping")
    envelope = {
        "schema_version": 1,
        "node_id": node,
        "region": normalized_region,
        "sample": dict(sample),
    }
    try:
        body = json.dumps(
            envelope,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ValueError("sample cannot be serialized as safe JSON") from exc
    headers = make_auth_headers(node, key, body)

    if not math.isfinite(timeout) or timeout <= 0 or timeout > 60:
        raise ValueError("upload timeout must be greater than 0 and at most 60 seconds")
    try:
        if client is None:
            response = httpx.post(
                endpoint,
                content=body,
                headers=headers,
                timeout=timeout,
                follow_redirects=False,
                trust_env=True,
                verify=create_verified_ssl_context(),
            )
        else:
            response = client.post(
                endpoint,
                content=body,
                headers=headers,
                timeout=timeout,
                follow_redirects=False,
            )
    except httpx.HTTPError as exc:
        raise VantageUploadError(f"collector request failed: {type(exc).__name__}") from exc
    if response.status_code != 201:
        raise VantageUploadError(f"collector rejected sample with HTTP {response.status_code}")
    try:
        result = response.json()
    except ValueError as exc:
        raise VantageUploadError("collector returned an invalid response") from exc
    if not isinstance(result, dict) or result.get("accepted") is not True:
        raise VantageUploadError("collector did not confirm sample acceptance")
    return result


class VantageStore:
    """SQLite-backed bounded storage for remote measurements from independent agents."""

    def __init__(
        self,
        path: Path | str,
        *,
        max_samples: int = DEFAULT_MAX_SAMPLES,
        manage_retention: bool = True,
    ) -> None:
        if not isinstance(max_samples, int) or isinstance(max_samples, bool) or not 1 <= max_samples <= 1_000_000:
            raise ValueError("max_samples must be between 1 and 1000000")
        self.path = Path(path).expanduser()
        self.max_samples = max_samples
        self.manage_retention = bool(manage_retention)
        self._nonce_cleanup_lock = threading.Lock()
        self._last_nonce_cleanup = 0.0
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=15, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout=15000")
        connection.execute("PRAGMA synchronous=NORMAL")
        return connection

    def _initialize(self) -> None:
        with closing(self._connect()) as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("PRAGMA synchronous=NORMAL")
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS samples (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    node_id TEXT NOT NULL,
                    region TEXT NOT NULL,
                    timestamp TEXT NOT NULL,
                    sequence INTEGER,
                    target TEXT NOT NULL,
                    host TEXT NOT NULL,
                    transport TEXT NOT NULL,
                    status TEXT NOT NULL,
                    rtt_ms REAL,
                    address TEXT,
                    packet_loss_pct REAL,
                    requested_mode TEXT,
                    fallback_reason TEXT
                )
                """
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_samples_timestamp ON samples(timestamp)"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_samples_vantage ON samples(node_id, target, transport, timestamp)"
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS auth_nonces (
                    node_id TEXT NOT NULL,
                    nonce TEXT NOT NULL,
                    expires_at REAL NOT NULL,
                    PRIMARY KEY (node_id, nonce)
                )
                """
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_auth_nonces_expiry ON auth_nonces(expires_at)"
            )
            if self.manage_retention:
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS store_meta (
                        key TEXT PRIMARY KEY,
                        value TEXT NOT NULL
                    )
                    """
                )
                retained_limit = connection.execute(
                    "SELECT value FROM store_meta WHERE key = 'max_samples'"
                ).fetchone()
                if retained_limit is None or retained_limit["value"] != str(self.max_samples):
                    # One startup reconciliation when the database is new or the
                    # configured cap changes. Normal appends use the integer PK.
                    connection.execute(
                        """
                        DELETE FROM samples
                        WHERE id NOT IN (
                            SELECT id FROM samples ORDER BY id DESC LIMIT ?
                        )
                        """,
                        (self.max_samples,),
                    )
                connection.execute(
                    """
                    INSERT INTO store_meta (key, value) VALUES ('max_samples', ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value
                    """,
                    (str(self.max_samples),),
                )

    def append_sample(self, sample: Mapping[str, Any]) -> int:
        if not self.manage_retention:
            raise RuntimeError("report-only vantage store cannot append samples")
        required = (
            "node_id", "region", "timestamp", "target", "host", "transport", "status"
        )
        if not isinstance(sample, Mapping) or any(key not in sample for key in required):
            raise ValueError("normalized sample is missing required fields")
        rtt = sample.get("rtt_ms")
        packet_loss = sample.get("packet_loss_pct")
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                cursor = connection.execute(
                    """
                    INSERT INTO samples (
                        node_id, region, timestamp, sequence, target, host, transport,
                        status, rtt_ms, address, packet_loss_pct, requested_mode,
                        fallback_reason
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        sample["node_id"], sample["region"], sample["timestamp"],
                        sample.get("sequence"), sample["target"], sample["host"],
                        sample["transport"], sample["status"], rtt, sample.get("address"),
                        packet_loss, sample.get("requested_mode"), sample.get("fallback_reason"),
                    ),
                )
                row_id = int(cursor.lastrowid)
                # Report-only stores never mutate retention. Collector stores
                # enforce their configured cap with an indexed primary-key delete.
                if self.manage_retention:
                    connection.execute(
                        "DELETE FROM samples WHERE id <= ?",
                        (row_id - self.max_samples,),
                    )
                connection.commit()
                return row_id
            except Exception:
                connection.rollback()
                raise

    def consume_nonce(
        self,
        node_id: str,
        nonce: str,
        *,
        now: float,
        ttl_seconds: int = REPLAY_TTL_SECONDS,
    ) -> bool:
        """Persist a signed-request nonce so replay protection survives restarts."""
        if not self.manage_retention:
            raise RuntimeError("report-only vantage store cannot consume replay nonces")
        if ttl_seconds < 1:
            raise ValueError("nonce TTL must be positive")
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                current = float(now)
                with self._nonce_cleanup_lock:
                    if current - self._last_nonce_cleanup >= 30:
                        connection.execute(
                            "DELETE FROM auth_nonces WHERE expires_at <= ?",
                            (current,),
                        )
                        self._last_nonce_cleanup = current
                connection.execute(
                    "INSERT INTO auth_nonces (node_id, nonce, expires_at) VALUES (?, ?, ?)",
                    (_validate_agent_id(node_id), nonce, current + ttl_seconds),
                )
                connection.commit()
                return True
            except sqlite3.IntegrityError:
                connection.rollback()
                return False
            except Exception:
                connection.rollback()
                raise

    def list_samples(
        self,
        *,
        hours: float = 24,
        node_id: str | None = None,
        target: str | None = None,
        limit: int = 5_000,
    ) -> list[dict[str, Any]]:
        if not math.isfinite(hours) or not 0 < hours <= 24 * 365:
            raise ValueError("hours must be greater than 0 and at most 8760")
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 100_000:
            raise ValueError("limit must be between 1 and 100000")
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat(timespec="milliseconds")
        clauses = ["timestamp >= ?"]
        parameters: list[Any] = [cutoff]
        if node_id is not None:
            clauses.append("node_id = ?")
            parameters.append(_validate_agent_id(node_id))
        if target is not None:
            if target not in _ALLOWED_TARGET_HOSTS:
                raise ValueError("unknown target filter")
            clauses.append("target = ?")
            parameters.append(target)
        parameters.append(limit)
        query = (
            "SELECT id, node_id, region, timestamp, sequence, target, host, transport, "
            "status, rtt_ms, address, packet_loss_pct, requested_mode, fallback_reason "
            "FROM samples WHERE " + " AND ".join(clauses) +
            " ORDER BY timestamp DESC, id DESC LIMIT ?"
        )
        with closing(self._connect()) as connection:
            rows = connection.execute(query, parameters).fetchall()
        return [dict(row) for row in rows]

    @staticmethod
    def _percentile(values: list[float], percentile: float) -> float | None:
        if not values:
            return None
        ordered = sorted(values)
        rank = max(1, math.ceil((percentile / 100) * len(ordered)))
        return round(ordered[rank - 1], 3)

    def summaries(self, *, hours: float = 24) -> list[dict[str, Any]]:
        if not math.isfinite(hours) or not 0 < hours <= 24 * 365:
            raise ValueError("hours must be greater than 0 and at most 8760")
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat(timespec="milliseconds")
        query = """
            SELECT node_id, region, timestamp, target, host, transport,
                   status, rtt_ms, packet_loss_pct
            FROM samples
            WHERE timestamp >= ?
            ORDER BY timestamp DESC, id DESC
        """
        groups: dict[tuple[str, str, str, str], dict[str, Any]] = {}
        with closing(self._connect()) as connection:
            cursor = connection.execute(query, (cutoff,))
            for row in cursor:
                key = (row["node_id"], row["region"], row["target"], row["transport"])
                item = groups.setdefault(
                    key,
                    {
                        "host": row["host"],
                        "samples": 0,
                        "successful_samples": 0,
                        "rtts": [],
                        "loss_values": [],
                        "last_rtt_ms": row["rtt_ms"],
                        "last_seen": row["timestamp"],
                    },
                )
                item["samples"] += 1
                if row["status"] == "up" and isinstance(row["rtt_ms"], (int, float)):
                    item["successful_samples"] += 1
                    item["rtts"].append(float(row["rtt_ms"]))
                if isinstance(row["packet_loss_pct"], (int, float)):
                    item["loss_values"].append(float(row["packet_loss_pct"]))

        summaries: list[dict[str, Any]] = []
        for (node_id, region, target, transport), item in groups.items():
            rtts = item["rtts"]
            loss_values = item["loss_values"]
            summaries.append(
                {
                    "node_id": node_id,
                    "region": region,
                    "region_source": "agent_reported",
                    "target": target,
                    "host": item["host"],
                    "transport": transport,
                    "samples": item["samples"],
                    "successful_samples": item["successful_samples"],
                    "failed_samples": item["samples"] - item["successful_samples"],
                    "availability_pct": round(
                        item["successful_samples"] / item["samples"] * 100, 2
                    ),
                    "rtt_min_ms": round(min(rtts), 3) if rtts else None,
                    "rtt_avg_ms": round(mean(rtts), 3) if rtts else None,
                    "rtt_p50_ms": round(median(rtts), 3) if rtts else None,
                    "rtt_p95_ms": self._percentile(rtts, 95),
                    "rtt_max_ms": round(max(rtts), 3) if rtts else None,
                    "packet_loss_pct_avg": round(mean(loss_values), 3) if loss_values else None,
                    "last_rtt_ms": item["last_rtt_ms"],
                    "last_seen": item["last_seen"],
                }
            )
        return sorted(
            summaries,
            key=lambda row: (row["node_id"], row["target"], row["transport"]),
        )


class VantageHTTPServer(ThreadingHTTPServer):
    """Threaded local collector server with a bounded socket timeout."""

    request_queue_size = 64

    def get_request(self):
        request, client_address = super().get_request()
        request.settimeout(10.0)
        return request, client_address


class SQLiteReplayGuard:
    """Replay guard backed by the collector database, including across restarts."""

    def __init__(self, store: VantageStore, *, clock: Any = time.time) -> None:
        self.store = store
        self.clock = clock

    def consume(self, node_id: str, nonce: str, *, now: float | None = None) -> bool:
        current = float(self.clock() if now is None else now)
        return self.store.consume_nonce(node_id, nonce, now=current)


def build_collector_handler(
    keys: Mapping[str, str],
    store: VantageStore,
    *,
    clock: Any = time.time,
    max_body_bytes: int = MAX_UPLOAD_BYTES,
) -> type[BaseHTTPRequestHandler]:
    """Build a bounded HTTP handler for signed agent telemetry.

    The caller must bind the returned handler to loopback. Remote-facing TLS is
    expected to terminate at a reverse proxy in front of this local collector.
    """
    if not keys:
        raise ValueError("at least one per-agent key must be configured")
    if len(keys) > MAX_KEY_COUNT:
        raise ValueError(f"at most {MAX_KEY_COUNT} per-agent keys may be configured")
    if (
        not isinstance(max_body_bytes, int)
        or isinstance(max_body_bytes, bool)
        or not 1 <= max_body_bytes <= MAX_UPLOAD_BYTES
    ):
        raise ValueError("max_body_bytes must be an integer between 1 and 65536")
    normalized_keys = {
        _validate_agent_id(node): _validate_secret(secret)
        for node, secret in keys.items()
    }
    if len(set(normalized_keys.values())) != len(normalized_keys):
        raise ValueError("Each agent must have a unique HMAC secret")
    replay_guard = SQLiteReplayGuard(store, clock=clock)

    class CollectorHandler(BaseHTTPRequestHandler):
        server_version = "DiscordAPIVantageCollector/1"
        sys_version = ""

        def _respond(self, status: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            if self.path == "/healthz":
                self._respond(200, {"status": "ok"})
            else:
                self._respond(404, {"error": "not_found"})

        def do_POST(self) -> None:
            if self.path != API_PATH:
                self._respond(404, {"error": "not_found"})
                return
            # Reject ambiguous HTTP request framing before reading a body.
            # The collector accepts a single Content-Length and never supports
            # Transfer-Encoding, preventing proxy/parser framing disagreement.
            if self.headers.get("Transfer-Encoding") is not None:
                self._respond(400, {"error": "transfer_encoding_not_supported"})
                return
            content_lengths = self.headers.get_all("Content-Length", [])
            if not content_lengths:
                self._respond(411, {"error": "content_length_required"})
                return
            if len(content_lengths) != 1:
                self._respond(400, {"error": "duplicate_content_length"})
                return
            raw_length = content_lengths[0].strip()
            if not raw_length.isascii() or not raw_length.isdigit():
                self._respond(400, {"error": "invalid_content_length"})
                return
            body_length = int(raw_length)
            if body_length < 1:
                self._respond(400, {"error": "empty_body"})
                return
            if body_length > max_body_bytes:
                self._respond(413, {"error": "payload_too_large"})
                return
            content_types = self.headers.get_all("Content-Type", [])
            if len(content_types) > 1:
                self._respond(400, {"error": "duplicate_content_type"})
                return
            content_type = (
                content_types[0].split(";", 1)[0].strip().casefold()
                if content_types
                else ""
            )
            if content_type != "application/json":
                self._respond(415, {"error": "content_type_must_be_json"})
                return

            try:
                # The collector server applies this limit before header parsing;
                # retain it through the bounded body read and response write.
                self.connection.settimeout(10.0)
                body = self.rfile.read(body_length)
            except (TimeoutError, OSError):
                self._respond(408, {"error": "body_read_timeout"})
                return
            if len(body) != body_length:
                self._respond(400, {"error": "incomplete_body"})
                return
            try:
                node_id = verify_auth(
                    normalized_keys,
                    self.headers,
                    body,
                    replay_guard,
                    now=float(clock()),
                )
                envelope = json.loads(body.decode("utf-8"))
                sample = normalize_upload(
                    envelope,
                    authenticated_node_id=node_id,
                    now=float(clock()),
                )
                row_id = store.append_sample(sample)
            except AuthenticationError as exc:
                self._respond(401, {"error": str(exc)[:160]})
                return
            except (UnicodeDecodeError, json.JSONDecodeError, TypeError, ValueError) as exc:
                self._respond(400, {"error": str(exc)[:160]})
                return
            except (OSError, sqlite3.Error):
                logger.exception("Could not persist an authenticated vantage sample")
                self._respond(500, {"error": "sample_persistence_failed"})
                return
            self._respond(201, {"accepted": True, "id": row_id, "node_id": node_id})

        def log_message(self, format: str, *args: Any) -> None:
            # Payloads, signatures and keys are intentionally never included in access logs.
            logger.debug("collector request from %s", self.client_address[0])

    return CollectorHandler
