from discord_api_trace.api_observer import (
    build_api_inventory,
    build_catalog_snapshot,
    compare_catalog_snapshots,
    parse_rate_limit_headers,
    probe_public_gateway,
    read_api_observer_state,
    run_api_observation,
)


def sample_catalog(version="10.0", extra_route=False):
    routes = [
        {"method": "GET", "path": "/gateway", "operation_id": "getGateway",
         "summary": "Get Gateway", "description": "Discover Gateway URL",
         "parameters": [], "security": [], "responses": ["200"]},
        {"method": "GET", "path": "/channels/{channel_id}", "operation_id": "getChannel",
         "summary": "Get Channel", "parameters": [{"name": "channel_id", "in": "path"}],
         "security": [], "responses": ["200"]},
        {"method": "POST", "path": "/channels/{channel_id}/messages", "operation_id": "createMessage",
         "summary": "Create Message", "parameters": [{"name": "channel_id", "in": "path"}],
         "security": [{"BotToken": []}], "responses": ["200"]},
        {"method": "GET", "path": "/oauth2/applications/@me", "operation_id": "getMyApplication",
         "summary": "Get My Application", "parameters": [],
         "security": [{"OAuth2": ["applications.read"]}], "responses": ["200"]},
    ]
    if extra_route:
        routes.append({"method": "GET", "path": "/new-route", "summary": "New route",
                       "parameters": [], "security": [], "responses": ["200"]})
    return {
        "stable": {"api_version": version, "routes": routes,
                   "components": {"schemas": [{"name": "Gateway", "type": "object"}]},
                   "component_definitions": {"schemas": {"Gateway": {"type": "object"}}}},
        "preview": {"api_version": version + "-preview", "routes": [],
                    "components": {}, "component_definitions": {}},
    }


def test_inventory_only_marks_explicit_public_gateway_get_as_runnable():
    inventory = build_api_inventory(sample_catalog())
    by_path = {item["path"]: item for item in inventory}
    assert by_path["/gateway"]["probe_policy"] == "allowlisted_public_get"
    assert by_path["/channels/{channel_id}"]["probe_policy"] == "metadata_only"
    assert by_path["/channels/{channel_id}"]["probe_reason"] == "path_parameters_required"
    assert by_path["/oauth2/applications/@me"]["probe_reason"] == "authentication_required"
    assert by_path["/channels/{channel_id}/messages"]["probe_reason"] == "non_read_method"


def test_catalog_snapshot_reports_added_removed_and_changed_operations():
    before = build_catalog_snapshot(sample_catalog())
    changed = sample_catalog(version="10.1", extra_route=True)
    changed["stable"]["routes"][0]["summary"] = "Get Gateway URL"
    del changed["stable"]["routes"][1]
    diff = compare_catalog_snapshots(before, build_catalog_snapshot(changed))
    assert diff["routes"]["added_count"] == 1
    assert diff["routes"]["removed_count"] == 1
    assert diff["routes"]["changed_count"] == 1
    assert diff["api_version_changed"] is True


def test_rate_limit_header_parser_keeps_only_allowlisted_fields_and_types():
    result = parse_rate_limit_headers({
        "X-RateLimit-Limit": "10", "X-RateLimit-Remaining": "3",
        "X-RateLimit-Reset-After": "2.5", "X-RateLimit-Scope": "global",
        "Retry-After": "2.5", "X-RateLimit-Reset": "1790000000",
        "Set-Cookie": "session=secret",
        "Authorization": "Bearer secret",
    })
    assert result == {"limit": 10, "remaining": 3, "reset_after_seconds": 2.5,
                      "scope": "global", "retry_after_seconds": 2.5,
                      "reset_at": "2026-09-21T14:13:20+00:00"}
    assert "secret" not in repr(result)


def test_gateway_probe_is_read_only_does_not_follow_redirects_and_does_not_store_body():
    import httpx
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, headers={
            "content-type": "application/json", "x-ratelimit-limit": "50",
            "x-ratelimit-remaining": "49", "x-ratelimit-reset-after": "1.0",
            "x-request-id": "req-safe-id", "set-cookie": "session=must-not-be-recorded",
        }, json={"url": "wss://gateway.discord.gg"})

    result = probe_public_gateway(transport=httpx.MockTransport(handler))
    assert len(seen) == 1
    assert seen[0].method == "GET"
    assert seen[0].url.host == "discord.com"
    assert seen[0].url.path == "/api/v10/gateway"
    assert "authorization" not in seen[0].headers
    assert result["http_status"] == 200
    assert result["status"] == "up"
    assert result["gateway_endpoint_available"] is True
    assert result["rate_limit"]["remaining"] == 49
    assert result["request_id"] == "req-safe-id"
    assert "session=must-not-be-recorded" not in repr(result)
    assert "body" not in result


def test_gateway_probe_marks_rate_limit_as_degraded_without_retrying():
    import httpx
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(429, headers={"retry-after": "3.5", "x-ratelimit-global": "true"})

    result = probe_public_gateway(transport=httpx.MockTransport(handler))
    assert len(seen) == 1
    assert result["status"] == "degraded"
    assert result["outcome"] == "rate_limited"
    assert result["rate_limit"]["retry_after_seconds"] == 3.5
    assert result["rate_limit"]["global"] is True


def test_api_observation_persists_bounded_history_and_openapi_baseline(tmp_path):
    import httpx

    def handler(request):
        return httpx.Response(200, headers={"content-type": "application/json"},
                              json={"url": "wss://gateway.discord.gg"})

    observation = run_api_observation(
        tmp_path, sample_catalog(), transport=httpx.MockTransport(handler)
    )
    stored = read_api_observer_state(tmp_path)
    assert observation["changes"]["baseline"] is True
    assert stored["latest"]["api_version"] == "10.0"
    assert len(stored["history"]) == 1
    assert stored["latest"]["probes"][0]["gateway_endpoint_available"] is True
    state = __import__("discord_api_trace.state", fromlist=["StateStore"]).StateStore(
        tmp_path / "state.json"
    ).load()
    assert state["api_catalog_snapshot"]["sources"]["stable"]["api_version"] == "10.0"


def test_api_observatory_subcommands_accept_trailing_json_flag():
    from discord_api_trace.api_catalog import build_parser

    parser = build_parser()
    assert parser.parse_args(["endpoints", "--json"]).json is True
    assert parser.parse_args(["observe", "--json"]).json is True
    refreshed = parser.parse_args(["observe", "--refresh-catalog", "--json"])
    assert refreshed.refresh_catalog is True and refreshed.json is True
    assert parser.parse_args(["history", "--json"]).json is True


def test_allowlisted_gateway_becomes_metadata_only_if_spec_adds_parameters():
    catalog = sample_catalog()
    catalog["stable"]["routes"][0]["parameters"] = [
        {"name": "encoding", "in": "query", "required": False}
    ]
    item = next(row for row in build_api_inventory(catalog) if row["path"] == "/gateway")
    assert item["probe_policy"] == "metadata_only"
    assert item["probe_reason"] == "parameters_present"


def test_api_contract_drift_is_published_to_shared_event_history(tmp_path):
    import httpx
    from discord_api_trace.state import StateStore

    def handler(request):
        return httpx.Response(200, headers={"content-type": "application/json"},
                              json={"url": "wss://gateway.discord.gg"})

    run_api_observation(tmp_path, sample_catalog(), transport=httpx.MockTransport(handler))
    changed = sample_catalog(version="10.1", extra_route=True)
    run_api_observation(tmp_path, changed, transport=httpx.MockTransport(handler))

    state = StateStore(tmp_path / "state.json").load()
    events = [event for event in state["events"] if event.get("type") == "api_contract_change"]
    assert len(events) == 1
    assert events[0]["source_id"] == "discord-api-openapi"
    assert events[0]["route_changes"]["added_count"] == 1
    assert "Discord API contract changed" in events[0]["title"]


def test_preview_gateway_operation_is_never_eligible_for_active_probe():
    catalog = sample_catalog()
    catalog["preview"]["routes"] = [
        {"method": "GET", "path": "/gateway", "parameters": [], "security": []}
    ]
    preview = next(
        item for item in build_api_inventory(catalog)
        if item["source"] == "preview" and item["path"] == "/gateway"
    )
    assert preview["probe_policy"] == "metadata_only"
    assert preview["probe_reason"] == "preview_or_unversioned_spec"


def test_gateway_probe_degrades_http_200_with_invalid_gateway_payload():
    import httpx

    result = probe_public_gateway(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, headers={"content-type": "application/json"},
                                       json={"unexpected": "shape"})
    ))
    assert result["http_status"] == 200
    assert result["status"] == "degraded"
    assert result["outcome"] == "invalid_gateway_payload"
    assert result["gateway_endpoint_available"] is False


def test_api_version_only_change_is_published_to_shared_event_history(tmp_path):
    import httpx
    from discord_api_trace.state import StateStore

    handler = lambda request: httpx.Response(
        200, headers={"content-type": "application/json"},
        json={"url": "wss://gateway.discord.gg"}
    )
    run_api_observation(tmp_path, sample_catalog(), transport=httpx.MockTransport(handler))
    run_api_observation(
        tmp_path, sample_catalog(version="10.1"),
        transport=httpx.MockTransport(handler)
    )
    events = StateStore(tmp_path / "state.json").load()["events"]
    api_events = [event for event in events if event.get("type") == "api_contract_change"]
    assert len(api_events) == 1
    assert api_events[0]["api_version_changed"] is True


def test_gateway_probe_does_not_follow_redirects_or_create_second_attempt():
    import httpx
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(302, headers={"location": "https://example.com/collect"})

    result = probe_public_gateway(transport=httpx.MockTransport(handler))
    assert len(seen) == 1
    assert result["http_status"] == 302
    assert result["status"] == "degraded"
    assert result["outcome"] == "redirect_not_followed"
    assert result["request_attempts"] == 1
    assert result["redirect_count"] == 0
    assert result["retry_count"] == 0


def test_deprecated_public_gateway_operation_is_metadata_only():
    catalog = sample_catalog()
    catalog["stable"]["routes"][0]["deprecated"] = True
    item = next(row for row in build_api_inventory(catalog) if row["path"] == "/gateway")
    assert item["probe_policy"] == "metadata_only"
    assert item["probe_reason"] == "deprecated_operation"
