"""Structural parsing and comparison for Discord's OpenAPI sources."""

from __future__ import annotations

import hashlib
import json
from typing import Any

HTTP_METHODS = frozenset({"get", "put", "post", "delete", "options", "head", "patch", "trace"})
COMPONENT_GROUPS = (
    "schemas",
    "parameters",
    "responses",
    "requestBodies",
    "headers",
    "securitySchemes",
    "examples",
    "callbacks",
    "links",
    "pathItems",
)
_UNORDERED_ARRAY_KEYS = frozenset(
    {"required", "enum", "parameters", "security", "tags", "allOf", "anyOf", "oneOf"}
)


def _canonicalize(value: Any, parent_key: str | None = None) -> Any:
    """Normalize JSON object keys and semantically unordered OpenAPI arrays."""
    if isinstance(value, dict):
        return {
            str(key): _canonicalize(item, str(key))
            for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))
        }
    if isinstance(value, list):
        items = [_canonicalize(item) for item in value]
        if parent_key in _UNORDERED_ARRAY_KEYS:
            items.sort(
                key=lambda item: json.dumps(
                    item,
                    sort_keys=True,
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
            )
        return items
    return value


def _fingerprint(value: Any) -> str:
    canonical = _canonicalize(value)
    serialized = json.dumps(canonical, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def parse_openapi_spec(payload: Any) -> dict[str, Any]:
    """Extract operation and component fingerprints from an OpenAPI document."""
    if not isinstance(payload, dict):
        raise ValueError("OpenAPI document must be a JSON object")
    version = str(payload.get("openapi") or "")
    if not version.startswith("3."):
        raise ValueError(f"Unsupported OpenAPI version: {version or 'missing'}")

    paths = payload.get("paths")
    if not isinstance(paths, dict):
        raise ValueError("OpenAPI document is missing its paths object")

    operations: dict[str, str] = {}
    operation_details: dict[str, dict[str, Any]] = {}
    for path, path_item in paths.items():
        if not isinstance(path, str) or not isinstance(path_item, dict):
            continue
        shared_parameters = path_item.get("parameters", [])
        for method, operation in path_item.items():
            method_lower = str(method).lower()
            if method_lower not in HTTP_METHODS or not isinstance(operation, dict):
                continue
            key = f"{method_lower.upper()} {path}"
            operations[key] = _fingerprint(
                {
                    "path_parameters": shared_parameters,
                    "operation": operation,
                }
            )
            details: dict[str, Any] = {}
            for field in ("operationId", "summary", "deprecated", "tags"):
                if field in operation:
                    details[field] = operation[field]
            operation_details[key] = details

    raw_components = payload.get("components") or {}
    if not isinstance(raw_components, dict):
        raise ValueError("OpenAPI components must be a JSON object")
    components: dict[str, dict[str, str]] = {}
    for group in COMPONENT_GROUPS:
        definitions = raw_components.get(group) or {}
        if not isinstance(definitions, dict):
            continue
        components[group] = {
            str(name): _fingerprint(definition)
            for name, definition in definitions.items()
        }

    info = payload.get("info") if isinstance(payload.get("info"), dict) else {}
    return {
        "openapi_version": version,
        "api_version": str(info.get("version") or ""),
        "operations": operations,
        "operation_details": operation_details,
        "components": components,
    }


def diff_openapi_specs(
    previous: dict[str, Any],
    current: dict[str, Any],
    source_id: str,
    source_label: str,
) -> list[dict[str, Any]]:
    """Compare two parsed snapshots and emit one event per changed API element."""
    events: list[dict[str, Any]] = []
    groups: list[tuple[str, dict[str, str], dict[str, str]]] = [
        ("operation", previous.get("operations", {}), current.get("operations", {})),
    ]
    previous_components = previous.get("components", {})
    current_components = current.get("components", {})
    for component_group in sorted(set(previous_components) | set(current_components)):
        groups.append(
            (
                component_group,
                previous_components.get(component_group, {}),
                current_components.get(component_group, {}),
            )
        )

    for kind, old_items, new_items in groups:
        if not isinstance(old_items, dict) or not isinstance(new_items, dict):
            continue
        for name in sorted(set(old_items) | set(new_items)):
            old_hash = old_items.get(name)
            new_hash = new_items.get(name)
            if old_hash == new_hash:
                continue
            if old_hash is None:
                change = "added"
            elif new_hash is None:
                change = "removed"
            else:
                change = "changed"

            potentially_breaking = change == "removed" and kind in {
                "operation",
                "schemas",
                "parameters",
                "requestBodies",
                "responses",
            }
            if potentially_breaking:
                impact = "potentially-breaking"
            elif change == "added":
                impact = "new-surface"
            else:
                impact = "review"

            identity = "|".join(
                (source_id, kind, name, change, str(old_hash or ""), str(new_hash or ""))
            )
            event_id = hashlib.sha256(identity.encode("utf-8")).hexdigest()
            event: dict[str, Any] = {
                "type": "openapi_change",
                "source_id": source_id,
                "source_label": source_label,
                "id": event_id,
                "title": f"{change.capitalize()} {kind}: {name}",
                "kind": kind,
                "name": name,
                "change": change,
                "impact": impact,
                "old_fingerprint": old_hash,
                "new_fingerprint": new_hash,
                "api_version": current.get("api_version", ""),
            }
            if kind == "operation":
                method, _, path = name.partition(" ")
                event["method"] = method
                event["path"] = path
                detail_source = current if change != "removed" else previous
                details = detail_source.get("operation_details", {}).get(name, {})
                for field in ("operationId", "summary", "deprecated", "tags"):
                    if field in details:
                        event[field] = details[field]
            events.append(event)

    if previous.get("api_version") != current.get("api_version"):
        old_version = str(previous.get("api_version") or "")
        new_version = str(current.get("api_version") or "")
        identity = f"{source_id}|api-version|{old_version}|{new_version}"
        events.append(
            {
                "type": "openapi_version_change",
                "source_id": source_id,
                "source_label": source_label,
                "id": hashlib.sha256(identity.encode("utf-8")).hexdigest(),
                "title": f"API spec version changed: {old_version or 'unknown'} -> {new_version or 'unknown'}",
                "change": "changed",
                "impact": "review",
                "old_version": old_version,
                "new_version": new_version,
            }
        )
    return events
