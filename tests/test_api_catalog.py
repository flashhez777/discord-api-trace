import json
import pytest
from discord_api_trace.api_catalog import (
    build_api_catalog, extract_gateway_events, extract_gateway_intents,
    extract_gateway_opcodes, extract_gateway_close_codes, extract_voice_opcodes,
    extract_voice_close_codes, extract_http_response_codes, extract_json_error_codes,
    parse_docs_index, read_api_catalog, write_api_catalog,
)

def make_spec(version="10.0"):
    return {
        "openapi": "3.1.0", "info": {"title": "Discord API", "version": version},
        "paths": {
            "/channels/{channel_id}": {
                "parameters": [{"name": "channel_id", "in": "path", "required": True, "schema": {"type": "string"}}],
                "get": {"operationId": "getChannel", "summary": "Get a channel", "tags": ["Channel"], "responses": {"200": {"description": "OK"}}},
                "delete": {"operationId": "deleteChannel", "deprecated": True, "responses": {"204": {"description": "Deleted"}}},
            }
        },
        "components": {
            "schemas": {"Channel": {"type": "object", "description": "A Discord channel", "properties": {"id": {"type": "string"}, "name": {"type": "string"}}, "required": ["id"]}},
            "securitySchemes": {"BotToken": {"type": "http", "scheme": "bearer"}},
            "pathItems": {"/guilds/{guild_id}": {"get": {"responses": {"200": {"description": "OK"}}}}},
        },
    }

def test_normalized_catalog_contains_all_routes_parameters_and_components():
    catalog = build_api_catalog({"stable_spec": json.dumps(make_spec())})
    stable = catalog["stable"]
    assert stable["operation_count"] == 2
    assert stable["component_count"] == 3
    get_route = next(route for route in stable["routes"] if route["method"] == "GET")
    assert get_route["operation_id"] == "getChannel"
    assert get_route["parameters"][0]["name"] == "channel_id"
    assert "Channel" in stable["component_definitions"]["schemas"]
    assert "BotToken" in stable["component_definitions"]["securitySchemes"]
    assert "/guilds/{guild_id}" in stable["component_definitions"]["pathItems"]

def test_preview_spec_is_kept_separate_from_stable():
    stable, preview = make_spec("10.0"), make_spec("10.1-preview")
    preview["paths"]["/preview"] = {"post": {"summary": "Preview route", "responses": {"200": {"description": "OK"}}}}
    catalog = build_api_catalog({"stable_spec": json.dumps(stable), "preview_spec": json.dumps(preview)})
    assert catalog["stable"]["operation_count"] == 2
    assert catalog["preview"]["operation_count"] == 3

def test_gateway_catalog_parses_send_receive_events_intents_and_opcodes():
    events = """## Send Events
| Name | Description |
|------|-------------|
| [Identify](/developers/events/gateway-events#identify) | Starts a session |
| [Heartbeat](/developers/events/gateway-events#heartbeat) | Maintains a session |
## Receive Events
| Name | Description |
|------|-------------|
| [Ready](/developers/events/gateway-events#ready) | Session is ready |
| [Message Create](/developers/events/gateway-events#message-create) | A message was created |
### Channels
"""
    parsed = extract_gateway_events(events)
    assert [item["name"] for item in parsed["send_events"]] == ["IDENTIFY", "HEARTBEAT"]
    assert [item["name"] for item in parsed["receive_events"]] == ["READY", "MESSAGE_CREATE"]
    intents = extract_gateway_intents("### List of Intents\nGUILDS (1 << 0)\nGUILD_MEMBERS (1 << 1)\nMESSAGE_CONTENT (1 << 15)\n### Caveats")
    assert [(item["name"], item["value"]) for item in intents] == [("GUILDS", 1), ("GUILD_MEMBERS", 2), ("MESSAGE_CONTENT", 32768)]
    assert intents[1]["privileged"] is True
    opcodes = extract_gateway_opcodes("### Gateway Opcodes\n| Code | Name | Client Action | Description |\n|---|---|---|---|\n| 0 | Dispatch | Receive | Event dispatched |\n| 10 | Hello | Receive | Heartbeat interval |\n\n### Close Codes")
    assert [item["code"] for item in opcodes] == ["0", "10"]

def test_docs_index_parser_keeps_categories_and_official_urls():
    pages = parse_docs_index("# Docs\n- [Gateway](https://docs.discord.com/developers/events/gateway.md): Gateway connections\n- [OAuth2](https://docs.discord.com/developers/topics/oauth2.md): OAuth2 scopes\n")
    assert pages[0]["category"] == "events"
    assert pages[1]["category"] == "topics"
    assert len(pages) == 2

def test_catalog_cache_round_trip(tmp_path):
    catalog = build_api_catalog({"stable_spec": json.dumps(make_spec())})
    path = write_api_catalog(tmp_path, catalog)
    assert path.is_file()
    assert read_api_catalog(tmp_path)["stable"]["operation_count"] == 2

def test_build_catalog_rejects_missing_stable_spec():
    with pytest.raises(ValueError, match="stable"):
        build_api_catalog({})

def test_status_reference_tables_are_kept_in_their_own_categories():
    source = """###### Gateway Opcodes
| Code | Name | Client Action | Description |
|------|------|---------------|-------------|
| 10 | Hello | Receive | Gateway heartbeat interval |
###### Gateway Close Event Codes
| Code | Description | Explanation | Reconnect |
|------|-------------|-------------|-----------|
| 4004 | Authentication failed | Token invalid | false |
## Voice
###### Voice Opcodes
| Code | Name | Sent By | Description | Binary |
|------|------|---------|-------------|--------|
| 1 | Select Protocol | client | Select voice protocol | |
###### Voice Close Event Codes
| Code | Description | Explanation |
|------|-------------|-------------|
| 4001 | Unknown opcode | Invalid voice opcode |
###### HTTP Response Codes
| Code | Meaning |
|------|---------|
| 429 (TOO MANY REQUESTS) | Rate limited |
###### JSON Error Codes
| Code | Meaning |
|------|---------|
| 50035 | Invalid form body |
"""
    assert [row["code"] for row in extract_gateway_opcodes(source)] == ["10"]
    assert extract_gateway_close_codes(source)[0]["reconnect"] == "false"
    assert extract_voice_opcodes(source)[0]["name"] == "Select Protocol"
    assert extract_voice_close_codes(source)[0]["code"] == "4001"
    assert extract_http_response_codes(source)[0]["code"] == "429 (TOO MANY REQUESTS)"
    assert extract_json_error_codes(source)[0]["code"] == "50035"



def test_operation_level_empty_security_overrides_document_security():
    from discord_api_trace.api_catalog import build_api_catalog

    spec = {
        "openapi": "3.1.0",
        "info": {"title": "Discord API", "version": "10.0"},
        "security": [{"BotToken": []}],
        "paths": {
            "/gateway": {
                "get": {
                    "operationId": "getGateway",
                    "summary": "Get Gateway",
                    "security": [],
                    "responses": {"200": {"description": "OK"}},
                }
            },
            "/channels": {
                "get": {
                    "operationId": "listChannels",
                    "summary": "List Channels",
                    "responses": {"200": {"description": "OK"}},
                }
            },
        },
    }
    catalog = build_api_catalog({"stable_spec": json.dumps(spec)})
    routes = {route["path"]: route for route in catalog["stable"]["routes"]}
    assert routes["/gateway"]["security"] == []
    assert routes["/channels"]["security"] == [{"BotToken": []}]


def test_catalog_cache_format_one_is_treated_as_stale_for_safe_refresh(tmp_path):
    import json
    from discord_api_trace.api_catalog import read_api_catalog

    path = tmp_path / "api-catalog.json"
    path.write_text(json.dumps({"format": 1, "stable": {}}), encoding="utf-8")
    assert read_api_catalog(tmp_path) is None
