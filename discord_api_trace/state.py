"""Atomic JSON state persistence."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

DEFAULT_STATE: dict[str, Any] = {
    "schema_version": 1,
    "initialized": False,
    "created_at": None,
    "last_scan_at": None,
    "heads": {},
    "initialized_sources": {},
    "etags": {},
    "last_modified": {},
    "known_updates": [],
    "events": [],
    "warnings": [],
}


class StateStore:
    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)

    def load(self) -> dict[str, Any]:
        if not self.path.exists():
            return json.loads(json.dumps(DEFAULT_STATE))
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            raise ValueError(f"Cannot read tracker state at {self.path}: {exc}") from exc
        if not isinstance(data, dict) or data.get("schema_version") != 1:
            raise ValueError(f"Unsupported or invalid state file: {self.path}")
        for key, default in DEFAULT_STATE.items():
            data.setdefault(key, json.loads(json.dumps(default)))
        return data

    def save(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(self.path.name + ".tmp")
        serialized = json.dumps(data, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
        try:
            with temporary.open("w", encoding="utf-8", newline="\n") as handle:
                handle.write(serialized)
                handle.flush()
                os.fsync(handle.fileno())
            temporary.replace(self.path)
        finally:
            if temporary.exists():
                temporary.unlink()
