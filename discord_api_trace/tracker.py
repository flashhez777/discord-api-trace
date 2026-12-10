"""Fetch, diff, and persist Discord API documentation changes."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .client import ApiClient, SourceError
from .parser import parse_changelog, parse_commits
from .state import StateStore

CHANGELOG_URL = "https://raw.githubusercontent.com/discord/discord-api-docs/main/developers/change-log.mdx"
DOCS_COMMITS_URL = "https://api.github.com/repos/discord/discord-api-docs/commits?per_page=50"
SPEC_COMMITS_URL = "https://api.github.com/repos/discord/discord-api-spec/commits?per_page=50"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _commit_events(commits: list[Any], previous_head: str | None, source_label: str) -> tuple[list[dict[str, Any]], str | None, bool]:
    if not commits:
        return [], previous_head, False
    current_head = commits[0].id
    if previous_head is None:
        return [], current_head, False
    for index, commit in enumerate(commits):
        if commit.id == previous_head:
            events = [
                {
                    "type": "repository_commit",
                    "source_id": commit.source_id,
                    "source_label": source_label,
                    "id": commit.id,
                    "title": commit.title,
                    "published_at": commit.published_at,
                    "url": commit.url,
                }
                for commit in commits[:index]
            ]
            return events, current_head, False
    events = [
        {
            "type": "repository_commit",
            "source_id": commit.source_id,
            "source_label": source_label,
            "id": commit.id,
            "title": commit.title,
            "published_at": commit.published_at,
            "url": commit.url,
        }
        for commit in commits
    ]
    return events, current_head, True


def scan(data_dir: Path | str, client: ApiClient | None = None) -> dict[str, Any]:
    """Run one scan. The first successful scan creates a quiet baseline."""
    owns_client = client is None
    api = client or ApiClient()
    store = StateStore(Path(data_dir) / "state.json")
    state = store.load()
    initial = not bool(state.get("initialized"))
    new_events: list[dict[str, Any]] = []
    errors: list[str] = []
    warnings: list[str] = []
    successful_sources = 0

    try:
        changelog_text, changelog_response = api.get_text(
            CHANGELOG_URL,
            etag=state["etags"].get("discord-changelog"),
            last_modified=state["last_modified"].get("discord-changelog"),
        )
        successful_sources += 1
        state["etags"]["discord-changelog"] = changelog_response.etag
        state["last_modified"]["discord-changelog"] = changelog_response.last_modified
        if changelog_text is not None:
            updates = parse_changelog(changelog_text)
            source_initial = not state["initialized_sources"].get("discord-changelog", False)
            known = set(state["known_updates"])
            for update in updates:
                if update.id not in known and not source_initial:
                    new_events.append({
                        "type": "changelog_update",
                        "source_id": "discord-changelog",
                        "source_label": "Discord Developer Changelog",
                        **update.to_dict(),
                    })
            state["known_updates"] = list(dict.fromkeys(state["known_updates"] + [item.id for item in updates]))[-2000:]
            state["initialized_sources"]["discord-changelog"] = True
    except (SourceError, ValueError) as exc:
        errors.append(str(exc))

    commit_sources = (
        ("discord-api-docs", DOCS_COMMITS_URL, "Discord API Docs", "Discord Developer Docs repository"),
        ("discord-api-spec", SPEC_COMMITS_URL, "Discord API Spec", "Discord OpenAPI specification"),
    )
    for source_id, url, label, description in commit_sources:
        try:
            payload, response = api.get_json(
                url,
                etag=state["etags"].get(source_id),
                last_modified=state["last_modified"].get(source_id),
            )
            successful_sources += 1
            state["etags"][source_id] = response.etag
            state["last_modified"][source_id] = response.last_modified
            if payload is None:
                continue
            commits = parse_commits(payload, source_id=source_id)
            source_initial = not state["initialized_sources"].get(source_id, False)
            events, new_head, history_gap = _commit_events(commits, state["heads"].get(source_id), label)
            state["initialized_sources"][source_id] = True
            if new_head:
                state["heads"][source_id] = new_head
            if history_gap and not initial:
                warnings.append(
                    f"{description}: the saved commit was older than the 50-commit fetch window; "
                    "the visible window has been reported, but older unseen commits may be missing."
                )
            if not source_initial:
                new_events.extend(events)
        except (SourceError, ValueError) as exc:
            errors.append(str(exc))

    if successful_sources:
        timestamp = utc_now()
        if state.get("created_at") is None:
            state["created_at"] = timestamp
        state["last_scan_at"] = timestamp
        state["initialized"] = True
        if new_events:
            existing_ids = {event.get("id") for event in state["events"]}
            filtered = [event for event in new_events if event.get("id") not in existing_ids]
            state["events"] = (filtered + state["events"])[:1000]
        state["warnings"] = warnings[-100:]
        store.save(state)
    elif not state.get("initialized"):
        warnings.append("No source could be reached; the baseline was not initialized.")

    result = {
        "initial_baseline": initial and successful_sources > 0,
        "timestamp": state.get("last_scan_at"),
        "sources_checked": successful_sources,
        "new_events": new_events,
        "errors": errors,
        "warnings": warnings,
        "state_path": str(store.path),
    }
    if owns_client:
        api.close()
    return result
