"""Versioned, atomic and merge-safe JSON state persistence."""

from __future__ import annotations

import json
import logging
import os
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

STATE_SCHEMA_VERSION = 4
EVENT_HISTORY_LIMIT = 10_000

DEFAULT_STATE: dict[str, Any] = {
    "schema_version": STATE_SCHEMA_VERSION,
    "initialized": False,
    "created_at": None,
    "last_attempt_at": None,
    "last_scan_at": None,
    "last_telemetry_at": None,
    "gateway_url": None,
    "gateway_url_fetched_at": None,
    "heads": {},
    "initialized_sources": {},
    "etags": {},
    "last_modified": {},
    "known_updates": [],
    "spec_snapshots": {},
    "source_health": {},
    "telemetry_latest": {},
    "telemetry_history": [],
    "status_page_snapshot": {},
    "status_history_last_fetched_at": None,
    "status_history_last_attempt_at": None,
    "status_history_last_error": None,
    "status_incident_history": [],
    "status_maintenance_history": [],
    "events": [],
    "warnings": [],
}



logger = logging.getLogger(__name__)

_WINDOWS_REPLACE_RETRYABLE_ERRORS = {5, 32, 33}
# Give transient antivirus, indexing and sync-provider file locks a little
# longer to clear. The previous state file is never deleted as a fallback.
_WINDOWS_REPLACE_MAX_ATTEMPTS = 10
_WINDOWS_REPLACE_MAX_DELAY_SECONDS = 0.8


def _replace_with_retry(source: Path, destination: Path) -> None:
    """Retry transient Windows file locks without sacrificing atomic replacement."""
    for attempt in range(_WINDOWS_REPLACE_MAX_ATTEMPTS):
        try:
            os.replace(source, destination)
            return
        except PermissionError as exc:
            winerror = getattr(exc, "winerror", None)
            if winerror not in _WINDOWS_REPLACE_RETRYABLE_ERRORS:
                raise
            if attempt + 1 >= _WINDOWS_REPLACE_MAX_ATTEMPTS:
                raise PermissionError(
                    f"Could not atomically replace tracker state file '{destination}' "
                    f"after {attempt + 1} attempts. The previous state file was preserved. "
                    "Check file permissions and read-only attributes, Windows Controlled "
                    "Folder Access, antivirus/indexing locks, or cloud-sync software."
                ) from exc
            # Access denied (5), sharing violation (32) and lock violation (33)
            # are commonly transient when security or sync software scans state.json.
            time.sleep(min(0.05 * (2 ** attempt), _WINDOWS_REPLACE_MAX_DELAY_SECONDS))



def _fresh_defaults() -> dict[str, Any]:
    return json.loads(json.dumps(DEFAULT_STATE))


def _event_key(event: dict[str, Any]) -> str:
    event_id = event.get("id")
    if event_id:
        # IDs are not globally unique across unrelated source systems.
        return "|".join(
            (
                str(event.get("source_id") or ""),
                str(event.get("type") or ""),
                str(event_id),
            )
        )
    return json.dumps(event, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _event_timestamp(event: dict[str, Any]) -> str:
    return str(
        event.get("detected_at")
        or event.get("published_at")
        or event.get("timestamp")
        or ""
    )


def _event_order_key(event: dict[str, Any]) -> tuple[int, float, str]:
    raw = _event_timestamp(event)
    if not raw:
        return (0, 0.0, "")
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return (1, parsed.timestamp(), raw)
    except (TypeError, ValueError, OverflowError):
        return (0, 0.0, raw)


class StateStore:
    """Atomic state store with a cross-process lock for writes and merge operations.

    Scanner and telemetry commands may run at the same time. A normal read/modify/write
    cycle can lose one command's changes even when each individual JSON write is atomic.
    save_merged() reloads the newest document under a process lock and applies only the
    sections owned by the caller, preserving unrelated sections and merging events.
    """

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self.lock_path = self.path.with_name(f"{self.path.name}.lock")

    @contextmanager
    def _exclusive_lock(self) -> Iterator[None]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.lock_path.open("a+b") as handle:
            if os.name == "nt":
                import msvcrt

                handle.seek(0, os.SEEK_END)
                if handle.tell() == 0:
                    handle.write(b"\0")
                    handle.flush()
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
                try:
                    yield
                finally:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def load(self) -> dict[str, Any]:
        if not self.path.exists():
            return _fresh_defaults()
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            raise ValueError(f"Cannot read tracker state at {self.path}: {exc}") from exc
        if not isinstance(data, dict):
            raise ValueError(f"Invalid tracker state file: {self.path}")

        version = data.get("schema_version", 1)
        if version in (1, 2, 3):
            # Additive migrations preserve publication and telemetry baselines.
            data["schema_version"] = STATE_SCHEMA_VERSION
        elif version != STATE_SCHEMA_VERSION:
            raise ValueError(
                f"Unsupported state schema version {version!r} in {self.path}; "
                f"expected 1, 2, 3, or {STATE_SCHEMA_VERSION}"
            )

        defaults = _fresh_defaults()
        for key, default in defaults.items():
            data.setdefault(key, default)

        mapping_sections = (
            "heads",
            "initialized_sources",
            "etags",
            "last_modified",
            "spec_snapshots",
            "source_health",
            "telemetry_latest",
            "status_page_snapshot",
        )
        list_sections = (
            "known_updates",
            "telemetry_history",
            "status_incident_history",
            "status_maintenance_history",
            "events",
            "warnings",
        )
        for key in mapping_sections:
            if not isinstance(data.get(key), dict):
                raise ValueError(f"Invalid '{key}' section in tracker state file: {self.path}")
        for key in list_sections:
            if not isinstance(data.get(key), list):
                raise ValueError(f"Invalid '{key}' section in tracker state file: {self.path}")
        return data

    def _write_unlocked(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data["schema_version"] = STATE_SCHEMA_VERSION
        serialized = json.dumps(data, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
        temporary_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                newline="\n",
                dir=self.path.parent,
                prefix=f".{self.path.name}.",
                suffix=".tmp",
                delete=False,
            ) as handle:
                temporary_path = Path(handle.name)
                handle.write(serialized)
                handle.flush()
                os.fsync(handle.fileno())
            _replace_with_retry(temporary_path, self.path)
        finally:
            if temporary_path is not None and temporary_path.exists():
                try:
                    temporary_path.unlink()
                except OSError:
                    # Do not mask the primary replace error with a cleanup error.
                    logger.warning(
                        "Could not remove temporary tracker state file %s",
                        temporary_path,
                        exc_info=True,
                    )

    def save(self, data: dict[str, Any]) -> None:
        """Atomically save a complete state document under the process lock."""
        with self._exclusive_lock():
            self._write_unlocked(data)

    def save_merged(
        self,
        data: dict[str, Any],
        *,
        sections: tuple[str, ...] | list[str],
        source_health_prefixes: tuple[str, ...] | list[str] = (),
        merge_events: bool = True,
    ) -> dict[str, Any]:
        """Merge caller-owned sections into the newest state and atomically persist.

        The caller passes only top-level sections it intentionally modified.
        source_health is merged by key-prefix because scanner and telemetry each own
        different namespaces within that shared mapping.
        """
        allowed = set(DEFAULT_STATE) - {"schema_version", "events", "source_health"}
        unknown = set(sections) - allowed
        if unknown:
            raise ValueError(f"Unknown state section(s): {', '.join(sorted(unknown))}")

        with self._exclusive_lock():
            latest = self.load()
            for section in sections:
                if section not in data:
                    raise ValueError(f"Missing caller state section: {section}")
                latest[section] = data[section]

            if source_health_prefixes:
                incoming_health = data.get("source_health", {})
                if not isinstance(incoming_health, dict):
                    raise ValueError("Caller source_health section must be an object")
                for key, value in incoming_health.items():
                    if any(str(key).startswith(prefix) for prefix in source_health_prefixes):
                        latest["source_health"][key] = value

            if merge_events:
                combined: dict[str, dict[str, Any]] = {}
                # Start with the concurrently persisted view, then merge the
                # caller's possibly newer events. Newer revisions win; ties
                # prefer the caller's current event payload.
                for event in list(latest.get("events", [])) + list(data.get("events", [])):
                    if not isinstance(event, dict):
                        continue
                    key = _event_key(event)
                    previous = combined.get(key)
                    if previous is None or _event_order_key(event) >= _event_order_key(previous):
                        combined[key] = event
                latest["events"] = sorted(
                    combined.values(),
                    key=_event_order_key,
                    reverse=True,
                )[:EVENT_HISTORY_LIMIT]

            self._write_unlocked(latest)
            return latest
