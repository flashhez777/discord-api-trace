import pytest

from discord_api_trace.spec_parser import diff_openapi_specs, parse_openapi_spec


def spec(paths=None, schemas=None, version="10.0"):
    return {
        "openapi": "3.1.0",
        "info": {"version": version},
        "paths": paths if paths is not None else {
            "/channels/{channel_id}": {
                "get": {
                    "operationId": "getChannel",
                    "summary": "Get a channel",
                    "responses": {"200": {"description": "ok"}},
                }
            }
        },
        "components": {
            "schemas": schemas if schemas is not None else {
                "Channel": {"type": "object", "properties": {"id": {"type": "string"}}}
            }
        },
    }


def test_parse_openapi_extracts_operations_and_component_fingerprints():
    parsed = parse_openapi_spec(spec())

    assert "GET /channels/{channel_id}" in parsed["operations"]
    assert parsed["operation_details"]["GET /channels/{channel_id}"]["operationId"] == "getChannel"
    assert "Channel" in parsed["components"]["schemas"]
    assert len(parsed["operations"]["GET /channels/{channel_id}"]) == 64


def test_openapi_parser_rejects_non_openapi_or_missing_paths():
    with pytest.raises(ValueError, match="Unsupported OpenAPI version"):
        parse_openapi_spec({"openapi": "2.0", "paths": {}})
    with pytest.raises(ValueError, match="missing its paths"):
        parse_openapi_spec({"openapi": "3.1.0"})


def test_diff_detects_added_removed_and_changed_api_elements():
    before = parse_openapi_spec(spec())
    after = parse_openapi_spec(
        spec(
            paths={
                "/channels/{channel_id}": {
                    "get": {
                        "operationId": "getChannel",
                        "parameters": [{"name": "with_counts", "in": "query"}],
                        "responses": {"200": {"description": "ok"}},
                    }
                },
                "/guilds/{guild_id}": {
                    "get": {"operationId": "getGuild", "responses": {"200": {"description": "ok"}}}
                },
            },
            schemas={"Guild": {"type": "object"}},
        )
    )

    events = diff_openapi_specs(before, after, "discord-api-spec-stable", "Stable spec")
    changes = {(event["kind"], event["name"], event["change"]) for event in events}

    assert ("operation", "GET /channels/{channel_id}", "changed") in changes
    assert ("operation", "GET /guilds/{guild_id}", "added") in changes
    assert ("schemas", "Channel", "removed") in changes
    assert ("schemas", "Guild", "added") in changes
    removed_schema = next(event for event in events if event["name"] == "Channel")
    assert removed_schema["impact"] == "potentially-breaking"
    changed_operation = next(event for event in events if event["name"] == "GET /channels/{channel_id}")
    assert changed_operation["operationId"] == "getChannel"


def test_unordered_openapi_arrays_do_not_create_false_positive_events():
    before = parse_openapi_spec(
        spec(
            schemas={
                "User": {
                    "type": "object",
                    "required": ["id", "username"],
                    "properties": {
                        "id": {"type": "string", "enum": ["b", "a"]},
                        "username": {"type": "string"},
                    },
                }
            }
        )
    )
    after = parse_openapi_spec(
        spec(
            schemas={
                "User": {
                    "properties": {
                        "username": {"type": "string"},
                        "id": {"enum": ["a", "b"], "type": "string"},
                    },
                    "required": ["username", "id"],
                    "type": "object",
                }
            }
        )
    )

    assert diff_openapi_specs(before, after, "stable", "Stable") == []


def test_api_version_change_is_reported():
    before = parse_openapi_spec(spec(version="10.0"))
    after = parse_openapi_spec(spec(version="11.0"))

    events = diff_openapi_specs(before, after, "preview", "Preview")

    assert any(event.get("old_version") == "10.0" and event.get("new_version") == "11.0" for event in events)
