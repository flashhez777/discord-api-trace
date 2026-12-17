"""Safe, local-only HTTP client trace spans for Discord API Trace."""

from __future__ import annotations

import math
import re
import secrets
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit


_SNOWFLAKE = re.compile(r"(?<!\\d)\\d{17,22}(?!\\d)")
_OPAQUE_SEGMENT = re.compile(r"^[A-Za-z0-9_.~-]{32,}$")
_SECRET_PREDECESSORS = frozenset(
    {
        "auth",
        "captcha",
        "handoff",
        "invites",
        "remote-auth",
        "tokens",
        "gift-codes",
        "setup-intents",
        "payment-sources",
    }
)


def new_trace_id() -> str:
    """Return a W3C-sized 128-bit trace identifier without propagating it upstream."""
    return secrets.token_hex(16)


def new_span_id() -> str:
    """Return a W3C-sized 64-bit span identifier."""
    return secrets.token_hex(8)


def safe_route(url: str) -> str:
    """Return a query-free route shape with likely identifiers and secrets redacted."""
    parts = urlsplit(str(url))
    path = parts.path or "/"
    segments = path.split("/")
    safe_segments: list[str] = []
    previous = ""
    redact_remaining = 0

    for segment in segments:
        if not segment:
            safe_segments.append("")
            previous = ""
            continue

        lowered = segment.casefold()
        if redact_remaining:
            safe_segments.append(":redacted")
            redact_remaining -= 1
        elif previous in _SECRET_PREDECESSORS:
            safe_segments.append(":redacted")
        elif lowered == "webhooks":
            safe_segments.append(segment)
            redact_remaining = 2
        elif _SNOWFLAKE.fullmatch(segment):
            safe_segments.append(":id")
        elif _OPAQUE_SEGMENT.fullmatch(segment):
            safe_segments.append(":redacted")
        else:
            safe_segments.append(segment)
        previous = lowered

    result = "/".join(safe_segments)
    if not result.startswith("/"):
        result = "/" + result
    return result or "/"


def start_client_span(
    url: str,
    *,
    method: str,
    trace_id: str,
    attempt: int,
) -> dict[str, Any]:
    """Create a span for one outbound HTTP attempt using only safe route metadata."""
    if not re.fullmatch(r"[0-9a-f]{32}", trace_id):
        raise ValueError("trace_id must be a 32-character lowercase hexadecimal identifier")
    if attempt < 1:
        raise ValueError("attempt must be at least 1")

    parts = urlsplit(url)
    route = safe_route(url)
    normalized_method = method.upper()
    return {
        "trace_id": trace_id,
        "span_id": new_span_id(),
        "parent_span_id": None,
        "name": f"{normalized_method} {route}",
        "kind": "client",
        "method": normalized_method,
        "scheme": parts.scheme.casefold(),
        "host": (parts.hostname or "").casefold(),
        "route": route,
        "attempt": attempt,
        "started_at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
    }


def _safe_header(value: Any, *, limit: int = 128) -> str | None:
    if value is None:
        return None
    text = "".join(character for character in str(value) if character.isprintable())
    text = text.strip()
    return text[:limit] or None


def finish_client_span(
    span: dict[str, Any],
    *,
    duration_ms: float,
    outcome: str,
    status_code: int | None = None,
    request_id: str | None = None,
    cf_ray: str | None = None,
    rate_limit_remaining: str | None = None,
    retry_after_seconds: float | None = None,
    redirect_count: int = 0,
    error_type: str | None = None,
) -> dict[str, Any]:
    """Finalize a span while retaining only allowlisted response correlation fields."""
    if not math.isfinite(float(duration_ms)) or duration_ms < 0:
        raise ValueError("duration_ms must be finite and non-negative")

    span["ended_at"] = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    span["duration_ms"] = round(float(duration_ms), 2)
    span["outcome"] = str(outcome)[:80]
    span["status"] = "ok" if outcome == "success" and not error_type else "error"
    if isinstance(status_code, int) and not isinstance(status_code, bool):
        span["http_status"] = status_code

    safe_request_id = _safe_header(request_id)
    safe_cf_ray = _safe_header(cf_ray)
    safe_remaining = _safe_header(rate_limit_remaining, limit=32)
    if safe_request_id:
        span["request_id"] = safe_request_id
    if safe_cf_ray:
        span["cf_ray"] = safe_cf_ray
    if safe_remaining:
        span["rate_limit_remaining"] = safe_remaining
    if (
        isinstance(retry_after_seconds, (int, float))
        and not isinstance(retry_after_seconds, bool)
        and math.isfinite(float(retry_after_seconds))
        and retry_after_seconds >= 0
    ):
        span["retry_after_seconds"] = round(float(retry_after_seconds), 3)
    if isinstance(redirect_count, int) and not isinstance(redirect_count, bool):
        span["redirect_count"] = max(0, redirect_count)
    if error_type:
        span["error_type"] = str(error_type)[:80]
    return span
