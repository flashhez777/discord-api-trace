"""Typed records used by the Discord API change tracker."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class ChangelogUpdate:
    id: str
    date_label: str
    title: str
    description: str
    tags: tuple[str, ...]
    url: str
    published_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["tags"] = list(self.tags)
        return data


@dataclass(frozen=True, slots=True)
class RepositoryCommit:
    id: str
    source_id: str
    title: str
    published_at: str
    url: str

    def to_dict(self) -> dict[str, str]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class FetchResult:
    body: str | bytes | None
    etag: str | None
    last_modified: str | None
    not_modified: bool = False
