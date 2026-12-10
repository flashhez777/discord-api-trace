"""Fetch Discord sources, compare API structures, and persist change events."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .client import ApiClient, SourceError
from .parser import parse_changelog, parse_commit_file_changes, parse_commits
from .spec_parser import diff_openapi_specs, parse_openapi_spec
from .state import StateStore

logger = logging.getLogger("discord_api_trace.tracker")

CHANGELOG_URL = "https://raw.githubusercontent.com/discord/discord-api-docs/main/developers/change-log.mdx"
DOCS_COMMITS_URL = "https://api.github.com/repos/discord/discord-api-docs/commits?per_page=100"
SPEC_COMMITS_URL = "https://api.github.com/repos/discord/discord-api-spec/commits?per_page=100"
DOCS_COMPARE_URL = "https://api.github.com/repos/discord/discord-api-docs/compare/{base}...{head}"

OPENAPI_SOURCES = (
    (
        "discord-api-spec-stable",
        "https://raw.githubusercontent.com/discord/discord-api-spec/main/specs/openapi.json",
        "Discord OpenAPI specification (stable)",
    ),
    (
        "discord-api-spec-preview",
        "https://raw.githubusercontent.com/discord/discord-api-spec/main/specs/openapi_preview.json",
        "Discord OpenAPI specification (preview)",
    ),
)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _commit_events(
    commits: list[Any],
    previous_head: str | None,
    source_label: str,
) -> tuple[list[dict[str, Any]], str | None, bool]:
    if not commits:
        return [], previous_head, False
    current_head = commits[0].id
    if previous_head is None:
        return [], current_head, False

    for index, commit in enumerate(commits):
        if commit.id == previous_head:
            return (
                [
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
                ],
                current_head,
                False,
            )

    return (
        [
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
        ],
        current_head,
        True,
    )


def _mark_health(
    state: dict[str, Any],
    source_id: str,
    status: str,
    message: str | None = None,
) -> None:
    entry: dict[str, Any] = {
        "status": status,
        "last_checked_at": utc_now(),
    }
    previous = state["source_health"].get(source_id, {})
    if isinstance(previous, dict) and previous.get("last_success_at"):
        entry["last_success_at"] = previous["last_success_at"]
    if status == "ok":
        entry["last_success_at"] = entry["last_checked_at"]
    if message:
        entry["message"] = message[:800]
    state["source_health"][source_id] = entry


def _unique_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    unique: list[dict[str, Any]] = []
    for event in events:
        event_id = str(event.get("id") or "")
        if event_id and event_id not in seen:
            seen.add(event_id)
            unique.append(event)
    return unique


def scan(data_dir: Path | str, client: ApiClient | None = None) -> dict[str, Any]:
    """Run one scan; individual source failures never advance that source's baseline."""
    owns_client = client is None
    api = client or ApiClient()
    store = StateStore(Path(data_dir) / "state.json")
    try:
        state = store.load()
    except Exception:
        if owns_client:
            api.close()
        raise

    initial = not bool(state.get("initialized"))
    new_events: list[dict[str, Any]] = []
    errors: list[str] = []
    warnings: list[str] = []
    successful_sources = 0

    try:
        # Official human-readable changelog.
        source_id = "discord-changelog"
        try:
            changelog_text, response = api.get_text(
                CHANGELOG_URL,
                etag=state["etags"].get(source_id),
                last_modified=state["last_modified"].get(source_id),
            )
            if changelog_text is not None:
                updates = parse_changelog(changelog_text)
                source_initial = not state["initialized_sources"].get(source_id, False)
                known = set(state["known_updates"])
                if not source_initial:
                    for update in updates:
                        if update.id not in known:
                            new_events.append(
                                {
                                    "type": "changelog_update",
                                    "source_id": source_id,
                                    "source_label": "Discord Developer Changelog",
                                    **update.to_dict(),
                                }
                            )
                state["known_updates"] = list(
                    dict.fromkeys(state["known_updates"] + [item.id for item in updates])
                )[-5000:]
                state["initialized_sources"][source_id] = True
            state["etags"][source_id] = response.etag
            state["last_modified"][source_id] = response.last_modified
            _mark_health(state, source_id, "ok")
            successful_sources += 1
            logger.info("Checked official Discord changelog%s", " (not modified)" if changelog_text is None else "")
        except (SourceError, ValueError) as exc:
            message = str(exc)
            errors.append(message)
            _mark_health(state, source_id, "error", message)
            logger.error("Discord changelog check failed: %s", message)

        # Commit history is a discovery signal. The compare endpoint provides
        # changed filenames so documentation-only edits are distinguishable.
        commit_sources = (
            ("discord-api-docs", DOCS_COMMITS_URL, "Discord API Docs", "Discord Developer Docs repository"),
            ("discord-api-spec", SPEC_COMMITS_URL, "Discord API Spec", "Discord OpenAPI specification repository"),
        )
        for source_id, url, label, description in commit_sources:
            try:
                payload, response = api.get_json(
                    url,
                    etag=state["etags"].get(source_id),
                    last_modified=state["last_modified"].get(source_id),
                )
                compare_failed = False
                compare_error_message: str | None = None
                if payload is not None:
                    commits = parse_commits(payload, source_id=source_id)
                    previous_head = state["heads"].get(source_id)
                    source_initial = not state["initialized_sources"].get(source_id, False)
                    events, new_head, history_gap = _commit_events(commits, previous_head, label)

                    if source_id == "discord-api-docs" and events and previous_head and not history_gap:
                        compare_url = DOCS_COMPARE_URL.format(base=previous_head, head=new_head)
                        try:
                            compare_payload, _ = api.get_json(compare_url)
                            if compare_payload is not None:
                                if not isinstance(compare_payload, dict):
                                    raise ValueError("GitHub compare response was not a JSON object")
                                if compare_payload.get("too_large"):
                                    warnings.append(
                                        "GitHub compare result was marked too_large; some documentation "
                                        "file details may be omitted."
                                    )
                                file_events = parse_commit_file_changes(
                                    compare_payload,
                                    source_id=source_id,
                                    revision=new_head or "",
                                    published_at=events[0].get("published_at") if events else None,
                                )
                                if file_events:
                                    events.extend(file_events)
                        except (SourceError, ValueError) as compare_error:
                            compare_failed = True
                            compare_error_message = (
                                f"Could not inspect changed documentation files: {compare_error}. "
                                "The commit-level event is recorded and the comparison will be retried."
                            )
                            warnings.append(compare_error_message)
                            logger.warning(compare_error_message)

                    if new_head and not compare_failed:
                        state["heads"][source_id] = new_head
                    if not compare_failed:
                        state["initialized_sources"][source_id] = True
                    if history_gap and not initial:
                        warning = (
                            f"{description}: the saved commit was older than the 100-commit fetch window; "
                            "the fetched window is reported, but older unseen commits may be missing."
                        )
                        warnings.append(warning)
                        logger.warning(warning)
                    if not source_initial:
                        new_events.extend(events)

                if compare_failed:
                    # Keep both the prior head and validators so the same comparison
                    # can be attempted again on the next scan.
                    _mark_health(state, source_id, "degraded", compare_error_message)
                    if compare_error_message:
                        errors.append(compare_error_message)
                else:
                    state["etags"][source_id] = response.etag
                    state["last_modified"][source_id] = response.last_modified
                    _mark_health(state, source_id, "ok")
                successful_sources += 1
                logger.info("Checked %s%s", description, " (not modified)" if payload is None else "")
            except (SourceError, ValueError) as exc:
                message = str(exc)
                errors.append(message)
                _mark_health(state, source_id, "error", message)
                logger.error("%s check failed: %s", description, message)

        # Compare Discord's standard and preview OpenAPI documents. Only hashes are
        # retained in state, not the full 1+ MB source documents.
        for source_id, url, label in OPENAPI_SOURCES:
            try:
                payload, response = api.get_json(
                    url,
                    etag=state["etags"].get(source_id),
                    last_modified=state["last_modified"].get(source_id),
                )
                if payload is None and source_id not in state["spec_snapshots"]:
                    # Recover if a validator exists but the locally stored snapshot
                    # has been removed or damaged independently of the state file.
                    payload, response = api.get_json(url)

                if payload is not None:
                    current_snapshot = parse_openapi_spec(payload)
                    previous_snapshot = state["spec_snapshots"].get(source_id)
                    if previous_snapshot is not None:
                        spec_events = diff_openapi_specs(
                            previous_snapshot,
                            current_snapshot,
                            source_id=source_id,
                            source_label=label,
                        )
                        detected_at = utc_now()
                        for event in spec_events:
                            event["detected_at"] = detected_at
                        new_events.extend(spec_events)
                        if spec_events:
                            logger.info(
                                "%s: detected %d structural API change(s)",
                                label,
                                len(spec_events),
                            )
                    state["spec_snapshots"][source_id] = current_snapshot
                    state["initialized_sources"][source_id] = True

                state["etags"][source_id] = response.etag
                state["last_modified"][source_id] = response.last_modified
                _mark_health(state, source_id, "ok")
                successful_sources += 1
                logger.info("Checked %s%s", label, " (not modified)" if payload is None else "")
            except (SourceError, ValueError) as exc:
                message = str(exc)
                errors.append(message)
                _mark_health(state, source_id, "error", message)
                logger.error("%s check failed: %s", label, message)

        attempted_at = utc_now()
        state["last_attempt_at"] = attempted_at
        if successful_sources:
            if state.get("created_at") is None:
                state["created_at"] = attempted_at
            state["last_scan_at"] = attempted_at
            state["initialized"] = True

            fresh_events = _unique_events(new_events)
            existing_ids = {
                str(event.get("id"))
                for event in state["events"]
                if isinstance(event, dict) and event.get("id")
            }
            fresh_events = [event for event in fresh_events if str(event.get("id")) not in existing_ids]
            fresh_events.sort(
                key=lambda event: str(event.get("published_at") or event.get("detected_at") or ""),
                reverse=True,
            )
            new_events = fresh_events
            if new_events:
                state["events"] = (new_events + state["events"])[:1500]
        elif not state.get("initialized"):
            warnings.append("No source could be reached; the baseline was not initialized.")

        state["warnings"] = warnings[-100:]
        # Persist health and the attempt time even when every upstream is down.
        store.save_merged(
            state,
            sections=(
                "initialized",
                "created_at",
                "last_attempt_at",
                "last_scan_at",
                "heads",
                "initialized_sources",
                "etags",
                "last_modified",
                "known_updates",
                "spec_snapshots",
                "warnings",
            ),
            source_health_prefixes=("discord-",),
        )

        logger.info(
            "Scan complete: %d source(s) checked, %d new event(s), %d error(s)",
            successful_sources,
            len(new_events),
            len(errors),
        )

    finally:
        if owns_client:
            api.close()

    return {
        "initial_baseline": initial and successful_sources > 0,
        "timestamp": state.get("last_scan_at"),
        "last_attempt_at": state.get("last_attempt_at"),
        "sources_checked": successful_sources,
        "new_events": new_events,
        "errors": errors,
        "warnings": warnings,
        "state_path": str(store.path),
        "spec_snapshots": {
            key: {
                "operations": len(value.get("operations", {})),
                "components": sum(len(items) for items in value.get("components", {}).values()),
            }
            for key, value in state.get("spec_snapshots", {}).items()
        },
    }
