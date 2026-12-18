"""Safe observability for Discord's documented REST API surface.

The OpenAPI catalogue is descriptive. Active requests are restricted to an
explicit public read-only allowlist; arbitrary operations are never replayed.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import secrets
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlsplit

import httpx

from .tls import create_verified_ssl_context

DISCORD_API_BASE = "https://discord.com/api/v10"
MAX_GATEWAY_RESPONSE_BYTES = 64 * 1024
API_OBSERVER_HISTORY_LIMIT = 1000
SAFE_PUBLIC_GET_ROUTES = frozenset({("GET", "/gateway")})
_PATH_PARAMETER_RE = re.compile(r"\{([^{}]+)\}")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _hash(value: Any) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _path_parameters(route: Mapping[str, Any]) -> list[str]:
    found = set(_PATH_PARAMETER_RE.findall(str(route.get("path") or "")))
    for item in route.get("parameters") or []:
        if isinstance(item, dict) and str(item.get("in") or "").casefold() == "path":
            name = str(item.get("name") or "").strip()
            if name:
                found.add(name)
    return sorted(found)


def _has_security(route: Mapping[str, Any]) -> bool:
    value = route.get("security")
    return isinstance(value, list) and bool(value)


def _policy(route: Mapping[str, Any]) -> tuple[str, str]:
    method = str(route.get("method") or "").upper()
    path = str(route.get("path") or "")
    if str(route.get("source") or "") != "stable":
        return "metadata_only", "preview_or_unversioned_spec"
    if route.get("deprecated"):
        return "metadata_only", "deprecated_operation"
    if method not in {"GET", "HEAD"}:
        return "metadata_only", "non_read_method"
    if _has_security(route):
        return "metadata_only", "authentication_required"
    if _path_parameters(route):
        return "metadata_only", "path_parameters_required"
    if route.get("parameters"):
        return "metadata_only", "parameters_present"
    if route.get("request_body"):
        return "metadata_only", "request_body_present"
    if (method, path) not in SAFE_PUBLIC_GET_ROUTES:
        return "metadata_only", "not_in_explicit_probe_allowlist"
    return "allowlisted_public_get", "explicit_public_read_only_allowlist"


def build_api_inventory(catalog: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Classify stable and preview operations without sending network requests."""
    inventory = []
    for source in ("stable", "preview"):
        spec = catalog.get(source)
        if not isinstance(spec, dict):
            continue
        for route in spec.get("routes") or []:
            if not isinstance(route, dict):
                continue
            policy, reason = _policy({**route, "source": source})
            inventory.append({
                "source": source,
                "api_version": str(spec.get("api_version") or "unknown"),
                "method": str(route.get("method") or "").upper(),
                "path": str(route.get("path") or ""),
                "operation_id": str(route.get("operation_id") or ""),
                "summary": str(route.get("summary") or ""),
                "deprecated": bool(route.get("deprecated")),
                "auth_required": _has_security(route),
                "path_parameters": _path_parameters(route),
                "probe_policy": policy,
                "probe_reason": reason,
            })
    inventory.sort(key=lambda item: (item["source"], item["path"], item["method"]))
    return inventory


def summarize_api_surface(catalog: Mapping[str, Any]) -> dict[str, Any]:
    inventory = build_api_inventory(catalog)
    summary = {
        "sources": {},
        "route_count": len(inventory),
        "probeable_count": sum(row["probe_policy"] == "allowlisted_public_get" for row in inventory),
        "metadata_only_count": sum(row["probe_policy"] == "metadata_only" for row in inventory),
        "deprecated_count": sum(row["deprecated"] for row in inventory),
    }
    for source in ("stable", "preview"):
        spec = catalog.get(source)
        if not isinstance(spec, dict):
            continue
        rows = [row for row in inventory if row["source"] == source]
        summary["sources"][source] = {
            "api_version": str(spec.get("api_version") or "unknown"),
            "operation_count": int(spec.get("operation_count") or len(rows)),
            "component_count": int(spec.get("component_count") or 0),
            "probeable_count": sum(row["probe_policy"] == "allowlisted_public_get" for row in rows),
        }
    return summary


def build_catalog_snapshot(catalog: Mapping[str, Any]) -> dict[str, Any]:
    snapshot: dict[str, Any] = {"sources": {}}
    for source in ("stable", "preview"):
        spec = catalog.get(source)
        if not isinstance(spec, dict):
            continue
        routes = {}
        for route in spec.get("routes") or []:
            if not isinstance(route, dict):
                continue
            method = str(route.get("method") or "").upper()
            path = str(route.get("path") or "")
            key = f"{method} {path}"
            fields = {
                "operation_id": route.get("operation_id"),
                "summary": route.get("summary"),
                "description": route.get("description"),
                "deprecated": bool(route.get("deprecated")),
                "parameters": route.get("parameters") or [],
                "request_body": bool(route.get("request_body")),
                "responses": route.get("responses") or [],
                "security": route.get("security") or [],
            }
            routes[key] = {"signature": _hash(fields), "method": method, "path": path,
                           "summary": str(route.get("summary") or "")}
        components = {}
        definitions = spec.get("component_definitions")
        if isinstance(definitions, dict):
            for group, values in definitions.items():
                if isinstance(values, dict):
                    components[str(group)] = {str(name): _hash(value) for name, value in values.items()}
        snapshot["sources"][source] = {
            "api_version": str(spec.get("api_version") or "unknown"),
            "routes": routes,
            "components": components,
        }
    return snapshot


def compare_catalog_snapshots(previous: Mapping[str, Any] | None, current: Mapping[str, Any]) -> dict[str, Any]:
    if not previous or not isinstance(previous.get("sources"), dict):
        return {
            "baseline": True, "api_version_changed": False,
            "routes": {"added_count": 0, "removed_count": 0, "changed_count": 0,
                       "added": [], "removed": [], "changed": []},
            "components": {"added_count": 0, "removed_count": 0, "changed_count": 0,
                           "added": [], "removed": [], "changed": []},
        }
    route_changes = {"added": [], "removed": [], "changed": []}
    component_changes = {"added": [], "removed": [], "changed": []}
    version_changed = False
    old_sources, new_sources = previous.get("sources") or {}, current.get("sources") or {}
    for source in sorted(set(old_sources) | set(new_sources)):
        old, new = old_sources.get(source) or {}, new_sources.get(source) or {}
        version_changed |= old.get("api_version") != new.get("api_version")
        old_routes, new_routes = old.get("routes") or {}, new.get("routes") or {}
        for key in sorted(set(new_routes) - set(old_routes)):
            route_changes["added"].append({"source": source, "key": key, "summary": new_routes[key].get("summary", "")})
        for key in sorted(set(old_routes) - set(new_routes)):
            route_changes["removed"].append({"source": source, "key": key, "summary": old_routes[key].get("summary", "")})
        for key in sorted(set(old_routes) & set(new_routes)):
            if old_routes[key].get("signature") != new_routes[key].get("signature"):
                route_changes["changed"].append({"source": source, "key": key,
                                                  "before": old_routes[key].get("summary", ""),
                                                  "after": new_routes[key].get("summary", "")})
        old_groups, new_groups = old.get("components") or {}, new.get("components") or {}
        for group in sorted(set(old_groups) | set(new_groups)):
            before, after = old_groups.get(group) or {}, new_groups.get(group) or {}
            for name in sorted(set(after) - set(before)):
                component_changes["added"].append({"source": source, "group": group, "name": name})
            for name in sorted(set(before) - set(after)):
                component_changes["removed"].append({"source": source, "group": group, "name": name})
            for name in sorted(set(before) & set(after)):
                if before[name] != after[name]:
                    component_changes["changed"].append({"source": source, "group": group, "name": name})
    def packed(changes: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
        return {
            "added_count": len(changes["added"]), "removed_count": len(changes["removed"]),
            "changed_count": len(changes["changed"]),
            **{name: rows[:100] for name, rows in changes.items()},
        }
    return {
        "baseline": False, "api_version_changed": version_changed,
        "routes": packed(route_changes), "components": packed(component_changes),
    }


def _retry_after(value: str | None) -> float | None:
    if not value:
        return None
    try:
        number = float(value)
        return round(max(0.0, number), 3) if math.isfinite(number) else None
    except ValueError:
        try:
            date = parsedate_to_datetime(value)
            if date.tzinfo is None:
                date = date.replace(tzinfo=timezone.utc)
            return round(max(0.0, (date - datetime.now(timezone.utc)).total_seconds()), 3)
        except (TypeError, ValueError, OverflowError):
            return None


def parse_rate_limit_headers(headers: Mapping[str, str]) -> dict[str, Any]:
    """Return a strict allowlist of numeric and bounded rate-limit metadata."""
    lowered = {str(key).casefold(): str(value).strip() for key, value in headers.items()}
    result: dict[str, Any] = {}
    for source, target in (("x-ratelimit-limit", "limit"), ("x-ratelimit-remaining", "remaining")):
        try:
            number = int(lowered[source])
            if number >= 0:
                result[target] = number
        except (KeyError, ValueError):
            pass
    for source, target in (("x-ratelimit-reset-after", "reset_after_seconds"), ("retry-after", "retry_after_seconds")):
        number = _retry_after(lowered.get(source))
        if number is not None:
            result[target] = number
    try:
        reset_epoch = float(lowered["x-ratelimit-reset"])
        if math.isfinite(reset_epoch) and 0 <= reset_epoch <= 253402300799:
            result["reset_at"] = datetime.fromtimestamp(reset_epoch, timezone.utc).isoformat(timespec="seconds")
    except (KeyError, ValueError, OverflowError, OSError):
        pass
    for source, target in (("x-ratelimit-scope", "scope"), ("x-ratelimit-bucket", "bucket")):
        value = lowered.get(source)
        if value and len(value) <= 128 and re.fullmatch(r"[A-Za-z0-9._:-]+", value):
            result[target] = value
    flag = lowered.get("x-ratelimit-global", "").casefold()
    if flag in {"true", "1"}:
        result["global"] = True
    elif flag in {"false", "0"}:
        result["global"] = False
    return result


def _safe_header_token(value: str | None) -> str | None:
    if not value:
        return None
    token = str(value).strip()
    return token if len(token) <= 128 and re.fullmatch(r"[A-Za-z0-9._:/-]+", token) else None


def _gateway_host(body: bytes) -> str | None:
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("url"), str):
        return None
    parsed = urlsplit(data["url"])
    host = (parsed.hostname or "").casefold().rstrip(".")
    return host if parsed.scheme.casefold() == "wss" and (host == "discord.gg" or host.endswith(".discord.gg")) else None


def probe_public_gateway(*, timeout: float = 8.0,
                         transport: httpx.BaseTransport | None = None) -> dict[str, Any]:
    """Make one bounded public GET, without credentials, redirects or retries."""
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or not 1 <= timeout <= 20:
        raise ValueError("timeout must be finite and between 1 and 20 seconds")
    url = f"{DISCORD_API_BASE}/gateway"
    base = {
        "id": "discord-api-gateway", "method": "GET", "route": "/api/v10/gateway",
        "host": "discord.com", "trace_id": secrets.token_hex(16),
        "span_id": secrets.token_hex(8), "started_at": utc_now(),
        "attempt": 1, "request_attempts": 1, "redirect_count": 0, "retry_count": 0,
    }
    started = time.perf_counter()
    request_headers = {
        "Accept": "application/json",
        "User-Agent": "DiscordAPITrace-APIObserver/0.12.0 (+https://github.com/flashhez777/discord-api-trace)",
        "Cache-Control": "no-cache",
        "Accept-Encoding": "identity",
    }
    try:
        with httpx.Client(timeout=httpx.Timeout(timeout), follow_redirects=False,
                          trust_env=True, verify=create_verified_ssl_context(),
                          transport=transport, headers=request_headers) as client:
            with client.stream("GET", url) as response:
                body = bytearray()
                for chunk in response.iter_bytes():
                    body.extend(chunk)
                    if len(body) > MAX_GATEWAY_RESPONSE_BYTES:
                        raise ValueError("Discord /gateway response exceeded the 64 KiB observer limit")
                code = int(response.status_code)
                is_json = response.headers.get("content-type", "").split(";", 1)[0].strip().lower() == "application/json"
                content_type = "application/json" if is_json else None
                gateway = _gateway_host(bytes(body)) if code == 200 and is_json else None
                rate = parse_rate_limit_headers(response.headers)
                request_id = _safe_header_token(response.headers.get("x-request-id"))
                cf_ray = _safe_header_token(response.headers.get("cf-ray"))
                http_version = str(response.http_version)
        duration = round(max(0.0, (time.perf_counter() - started) * 1000), 2)
        if code == 429:
            status, outcome = "degraded", "rate_limited"
        elif 200 <= code < 300 and gateway is not None:
            status, outcome = "up", "success"
        elif 200 <= code < 300:
            status, outcome = "degraded", "invalid_gateway_payload"
        elif 300 <= code < 400:
            status, outcome = "degraded", "redirect_not_followed"
        else:
            status, outcome = "down", "http_error"
        result = {**base, "status": status, "outcome": outcome, "http_status": code,
                  "http_version": http_version, "content_type": content_type,
                  "duration_ms": duration, "body_bytes": len(body),
                  "gateway_endpoint_available": gateway is not None,
                  "gateway_host": gateway, "rate_limit": rate}
        if request_id:
            result["request_id"] = request_id
        if cf_ray:
            result["cf_ray"] = cf_ray
        return result
    except (httpx.TimeoutException, httpx.RequestError, ValueError) as exc:
        duration = round(max(0.0, (time.perf_counter() - started) * 1000), 2)
        return {**base, "status": "unavailable" if isinstance(exc, (httpx.TimeoutException, httpx.RequestError)) else "down",
                "outcome": "timeout" if isinstance(exc, httpx.TimeoutException) else "network_error" if isinstance(exc, httpx.RequestError) else "invalid_response",
                "error_type": type(exc).__name__,
                "error": "Request timed out" if isinstance(exc, httpx.TimeoutException) else "HTTPS request failed" if isinstance(exc, httpx.RequestError) else "Response was invalid or exceeded the observer size limit",
                "duration_ms": duration,
                "rate_limit": {}, "gateway_endpoint_available": False}


def read_api_observer_state(data_dir: str | Path) -> dict[str, Any]:
    from .state import StateStore
    state = StateStore(Path(data_dir).expanduser() / "state.json").load()
    history = state.get("api_observer_history")
    return {"latest": state.get("api_observer_latest") or None,
            "history": [row for row in history if isinstance(row, dict)] if isinstance(history, list) else []}


def run_api_observation(data_dir: str | Path, catalog: Mapping[str, Any], *,
                        timeout: float = 8.0,
                        transport: httpx.BaseTransport | None = None) -> dict[str, Any]:
    """Probe the safe allowlist, detect API contract drift, and persist the result."""
    from .state import StateStore
    store = StateStore(Path(data_dir).expanduser() / "state.json")
    state = store.load()
    snapshot = build_catalog_snapshot(catalog)
    changes = compare_catalog_snapshots(state.get("api_catalog_snapshot"), snapshot)
    probe = probe_public_gateway(timeout=timeout, transport=transport)
    observation = {
        "timestamp": utc_now(),
        "api_version": str((catalog.get("stable") or {}).get("api_version") or "unknown"),
        "surface": summarize_api_surface(catalog),
        "changes": changes,
        "probes": [probe],
    }
    history = state.get("api_observer_history")
    history = [row for row in history if isinstance(row, dict)] if isinstance(history, list) else []
    if not changes.get("baseline"):
        route_changes = changes.get("routes") or {}
        component_changes = changes.get("components") or {}
        route_total = sum(int(route_changes.get(key + "_count") or 0) for key in ("added", "removed", "changed"))
        component_total = sum(int(component_changes.get(key + "_count") or 0) for key in ("added", "removed", "changed"))
        if route_total or component_total or changes.get("api_version_changed"):
            observation_id = _hash({"timestamp": observation["timestamp"], "changes": changes})[:24]
            state_events = state.get("events")
            if not isinstance(state_events, list):
                state_events = []
            state_events.insert(0, {
                "id": "discord-api-contract-" + observation_id,
                "source_id": "discord-api-openapi",
                "type": "api_contract_change",
                "detected_at": observation["timestamp"],
                "title": "Discord API contract changed",
                "description": (
                    f"OpenAPI drift: version changed={bool(changes.get('api_version_changed'))}; "
                    f"REST routes +{route_changes.get('added_count', 0)} / "
                    f"-{route_changes.get('removed_count', 0)} / ~{route_changes.get('changed_count', 0)}; "
                    f"components +{component_changes.get('added_count', 0)} / "
                    f"-{component_changes.get('removed_count', 0)} / ~{component_changes.get('changed_count', 0)}."
                ),
                "api_version_changed": bool(changes.get("api_version_changed")),
                "route_changes": route_changes,
                "component_changes": component_changes,
            })
            state["events"] = state_events
    state["api_observer_latest"] = observation
    state["api_observer_history"] = (history + [observation])[-API_OBSERVER_HISTORY_LIMIT:]
    state["api_catalog_snapshot"] = snapshot
    store.save_merged(state, sections=("api_observer_latest", "api_observer_history", "api_catalog_snapshot"))
    return observation
