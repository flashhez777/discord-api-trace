from discord_api_trace.state import StateStore


def test_state_store_round_trips_json(tmp_path):
    store = StateStore(tmp_path / "state.json")
    state = {
        "schema_version": 1,
        "heads": {"discord-api-docs": "abc"},
        "known_updates": ["update-1"],
    }

    store.save(state)

    loaded = store.load()
    assert loaded["heads"] == state["heads"]
    assert loaded["known_updates"] == state["known_updates"]
    assert loaded["schema_version"] == 1
    assert not list(tmp_path.glob("*.tmp"))


def test_state_store_returns_default_for_missing_file(tmp_path):
    state = StateStore(tmp_path / "missing.json").load()

    assert state["schema_version"] == 1
    assert state["heads"] == {}
    assert state["known_updates"] == []
