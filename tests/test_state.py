import json

import pytest

from discord_api_trace.state import STATE_SCHEMA_VERSION, StateStore


def test_state_store_round_trips_json(tmp_path):
    store = StateStore(tmp_path / "state.json")
    state = {
        "schema_version": STATE_SCHEMA_VERSION,
        "heads": {"discord-api-docs": "abc"},
        "known_updates": ["old-update"],
        "spec_snapshots": {"stable": {"operations": {}}},
        "telemetry_latest": {"overall": "operational"},
        "telemetry_history": [{"timestamp": "2026-12-10T00:00:00+00:00"}],
    }

    store.save(state)

    loaded = store.load()
    assert loaded["heads"] == state["heads"]
    assert loaded["known_updates"] == state["known_updates"]
    assert loaded["spec_snapshots"] == state["spec_snapshots"]
    assert loaded["telemetry_latest"] == state["telemetry_latest"]
    assert loaded["telemetry_history"] == state["telemetry_history"]
    assert loaded["gateway_url"] is None
    assert loaded["schema_version"] == STATE_SCHEMA_VERSION
    assert not list(tmp_path.glob("*.tmp"))


def test_state_store_returns_default_for_missing_file(tmp_path):
    state = StateStore(tmp_path / "missing.json").load()

    assert state["schema_version"] == STATE_SCHEMA_VERSION
    assert state["heads"] == {}
    assert state["known_updates"] == []
    assert state["spec_snapshots"] == {}
    assert state["telemetry_latest"] == {}
    assert state["telemetry_history"] == []
    assert state["gateway_url"] is None


@pytest.mark.parametrize("old_version", [1, 2, 3])
def test_state_store_migrates_old_versions_without_losing_baselines(tmp_path, old_version):
    path = tmp_path / "state.json"
    old = {
        "schema_version": old_version,
        "initialized": True,
        "heads": {"discord-api-docs": "old-head"},
        "known_updates": ["old-update"],
        "events": [{"id": "old-event"}],
    }
    path.write_text(json.dumps(old), encoding="utf-8")

    state = StateStore(path).load()

    assert state["schema_version"] == STATE_SCHEMA_VERSION
    assert state["heads"] == {"discord-api-docs": "old-head"}
    assert state["known_updates"] == ["old-update"]
    assert state["events"] == [{"id": "old-event"}]
    assert state["spec_snapshots"] == {}
    assert state["telemetry_latest"] == {}


def test_state_store_rejects_corrupt_state_sections(tmp_path):
    path = tmp_path / "state.json"
    path.write_text(json.dumps({"schema_version": STATE_SCHEMA_VERSION, "heads": []}), encoding="utf-8")

    with pytest.raises(ValueError, match="heads"):
        StateStore(path).load()


def test_state_store_rejects_unknown_future_schema(tmp_path):
    path = tmp_path / "state.json"
    path.write_text(json.dumps({"schema_version": 999}), encoding="utf-8")

    with pytest.raises(ValueError, match="Unsupported state schema"):
        StateStore(path).load()



def test_merged_saves_preserve_concurrent_scanner_and_telemetry_updates(tmp_path):
    store = StateStore(tmp_path / "state.json")
    original_scanner_view = store.load()
    original_telemetry_view = store.load()

    original_scanner_view["heads"]["discord-api-docs"] = "new-head"
    original_scanner_view["source_health"]["discord-api-docs"] = {
        "status": "ok",
        "last_checked_at": "2026-12-10T00:00:01+00:00",
    }
    original_scanner_view["events"].insert(0, {"id": "scanner-event", "detected_at": "2026-12-10T00:00:01+00:00"})

    original_telemetry_view["telemetry_latest"] = {"overall": "operational"}
    original_telemetry_view["source_health"]["telemetry:discord-web"] = {
        "status": "up",
        "last_checked_at": "2026-12-10T00:00:02+00:00",
    }
    original_telemetry_view["events"].insert(0, {"id": "telemetry-event", "detected_at": "2026-12-10T00:00:02+00:00"})

    store.save_merged(
        original_scanner_view,
        sections=("heads",),
        source_health_prefixes=("discord-",),
    )
    store.save_merged(
        original_telemetry_view,
        sections=("telemetry_latest",),
        source_health_prefixes=("telemetry:",),
    )

    merged = store.load()
    assert merged["heads"]["discord-api-docs"] == "new-head"
    assert merged["telemetry_latest"] == {"overall": "operational"}
    assert "discord-api-docs" in merged["source_health"]
    assert "telemetry:discord-web" in merged["source_health"]
    assert {event["id"] for event in merged["events"]} == {"scanner-event", "telemetry-event"}


def test_merged_save_rejects_unknown_owned_sections(tmp_path):
    store = StateStore(tmp_path / "state.json")

    with pytest.raises(ValueError, match="Unknown state section"):
        store.save_merged(store.load(), sections=("not-a-state-section",))


def test_merged_save_keeps_newest_revision_for_same_event_identity(tmp_path):
    store = StateStore(tmp_path / "state.json")
    old_event = {
        "id": "status-component:voice-fra",
        "type": "status_component_change",
        "source_id": "discord-live-telemetry",
        "title": "Frankfurt: operational → degraded",
        "detected_at": "2026-12-10T00:00:01+00:00",
    }
    new_event = {
        **old_event,
        "title": "Frankfurt: degraded → operational",
        "detected_at": "2026-12-10T00:00:02+00:00",
    }
    store.save({**store.load(), "events": [old_event]})
    stale_view_with_new_event = store.load()
    stale_view_with_new_event["events"] = [new_event]

    store.save_merged(stale_view_with_new_event, sections=())

    saved = store.load()
    assert len(saved["events"]) == 1
    assert saved["events"][0]["title"] == "Frankfurt: degraded → operational"
    assert saved["events"][0]["detected_at"] == "2026-12-10T00:00:02+00:00"


def test_merged_save_keeps_same_event_id_from_different_sources(tmp_path):
    store = StateStore(tmp_path / "state.json")
    scanner_event = {
        "id": "shared-id",
        "type": "changelog_update",
        "source_id": "discord-changelog",
        "detected_at": "2026-12-10T00:00:01+00:00",
    }
    telemetry_event = {
        "id": "shared-id",
        "type": "status_component_change",
        "source_id": "discord-live-telemetry",
        "detected_at": "2026-12-10T00:00:02+00:00",
    }
    store.save({**store.load(), "events": [scanner_event]})
    incoming = store.load()
    incoming["events"] = [telemetry_event]

    store.save_merged(incoming, sections=())

    assert {event["source_id"] for event in store.load()["events"]} == {
        "discord-changelog",
        "discord-live-telemetry",
    }

def _windows_access_denied(path):
    error = PermissionError(5, "Access is denied", str(path))
    error.winerror = 5
    return error


def test_state_store_retries_transient_windows_replace_access_denied(tmp_path, monkeypatch):
    import time

    from discord_api_trace import state as state_module

    store = StateStore(tmp_path / "state.json")
    real_replace = state_module.os.replace
    failures_remaining = 2
    attempts = 0

    def replace_with_transient_lock(source, destination):
        nonlocal attempts, failures_remaining
        attempts += 1
        if failures_remaining:
            failures_remaining -= 1
            raise _windows_access_denied(destination)
        real_replace(source, destination)

    monkeypatch.setattr(state_module.os, "replace", replace_with_transient_lock)
    monkeypatch.setattr(time, "sleep", lambda _seconds: None)

    store.save({"heads": {"discord-api-docs": "recovered"}})

    assert attempts == 3
    assert StateStore(store.path).load()["heads"]["discord-api-docs"] == "recovered"
    assert not list(tmp_path.glob(".state.json.*.tmp"))


def test_state_store_preserves_previous_file_when_replace_stays_denied(tmp_path, monkeypatch):
    import time

    from discord_api_trace import state as state_module

    store = StateStore(tmp_path / "state.json")
    store.save({"heads": {"discord-api-docs": "known-good"}})
    original_bytes = store.path.read_bytes()
    attempts = 0

    def always_denied(_source, destination):
        nonlocal attempts
        attempts += 1
        raise _windows_access_denied(destination)

    monkeypatch.setattr(state_module.os, "replace", always_denied)
    monkeypatch.setattr(time, "sleep", lambda _seconds: None)

    with pytest.raises(PermissionError, match="previous state file was preserved"):
        store.save({"heads": {"discord-api-docs": "must-not-corrupt"}})

    assert attempts == state_module._WINDOWS_REPLACE_MAX_ATTEMPTS
    assert store.path.read_bytes() == original_bytes
    assert not list(tmp_path.glob(".state.json.*.tmp"))

