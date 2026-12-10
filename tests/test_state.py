import json

import pytest

from discord_api_trace.state import STATE_SCHEMA_VERSION, StateStore


def test_state_store_round_trips_json(tmp_path):
    store = StateStore(tmp_path / "state.json")
    state = {
        "schema_version": STATE_SCHEMA_VERSION,
        "heads": {"discord-api-docs": "abc"},
        "known_updates": ["update-1"],
        "spec_snapshots": {"stable": {"operations": {}}},
    }

    store.save(state)

    loaded = store.load()
    assert loaded["heads"] == state["heads"]
    assert loaded["known_updates"] == state["known_updates"]
    assert loaded["spec_snapshots"] == state["spec_snapshots"]
    assert loaded["schema_version"] == STATE_SCHEMA_VERSION
    assert not list(tmp_path.glob("*.tmp"))


def test_state_store_returns_default_for_missing_file(tmp_path):
    state = StateStore(tmp_path / "missing.json").load()

    assert state["schema_version"] == STATE_SCHEMA_VERSION
    assert state["heads"] == {}
    assert state["known_updates"] == []
    assert state["spec_snapshots"] == {}


def test_state_store_migrates_v1_without_losing_existing_baselines(tmp_path):
    path = tmp_path / "state.json"
    old = {
        "schema_version": 1,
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


def test_state_store_rejects_corrupt_state_sections(tmp_path):
    path = tmp_path / "state.json"
    path.write_text(json.dumps({"schema_version": 2, "heads": []}), encoding="utf-8")

    with pytest.raises(ValueError, match="heads"):
        StateStore(path).load()


def test_state_store_rejects_unknown_future_schema(tmp_path):
    path = tmp_path / "state.json"
    path.write_text(json.dumps({"schema_version": 999}), encoding="utf-8")

    with pytest.raises(ValueError, match="Unsupported state schema"):
        StateStore(path).load()
