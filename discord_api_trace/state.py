"""Versioned, atomic JSON state persistence."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

STATE_SCHEMA_VERSION = 2

DEFAULT_STATE: dict[str, Any] = {
    "schema_version": STATE_SCHEMA_VERSION,
    "initialized": False,
    "created_at": None,
    "last_attempt_at": None,
    "last_scan_at": None,
    "heads": {},
    "initialized_sources": {},
    "etags": {},
    "last_modified": {},
    "known_updates": [],
    "spec_snapshots": {},
    "source_health": {},
    "events": [],
    "warnings": [],
}


def _fresh_defaults() -> dict[str, Any]:
    return json.loads(json.dumps(DEFAULT_STATE))


class StateStore:
    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)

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
        if version == 1:
            # Preserve the 0.0.x changelog and commit baselines during migration.
            data["schema_version"] = STATE_SCHEMA_VERSION
            data.setdefault("spec_snapshots", {})
            data.setdefault("source_health", {})
        elif version != STATE_SCHEMA_VERSION:
            raise ValueError(
                f"Unsupported state schema version {version!r} in {self.path}; "
                f"expected 1 or {STATE_SCHEMA_VERSION}"
            )

        defaults = _fresh_defaults()
        for key, default in defaults.items():
            data.setdefault(key, default)
        for key in ("heads", "initialized_sources", "etags", "last_modified", "spec_snapshots", "source_health"):
            if not isinstance(data.get(key), dict):
                raise ValueError(f"Invalid '{key}' section in tracker state file: {self.path}")
        for key in ("known_updates", "events", "warnings"):
            if not isinstance(data.get(key), list):
                raise ValueError(f"Invalid '{key}' section in tracker state file: {self.path}")
        return data

    def save(self, data: dict[str, Any]) -> None:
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
            os.replace(temporary_path, self.path)
        finally:
            if temporary_path is not None and temporary_path.exists():
                temporary_path.unlink()
