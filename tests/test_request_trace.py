from discord_api_trace.request_trace import (
    finish_client_span,
    new_span_id,
    new_trace_id,
    safe_route,
    start_client_span,
)


def test_trace_and_span_ids_have_w3c_sizes():
    assert len(new_trace_id()) == 32
    assert len(new_span_id()) == 16
    assert set(new_trace_id()) <= set("0123456789abcdef")


def test_safe_route_drops_query_and_redacts_snowflakes_and_secret_path_segments():
    route = safe_route(
        "https://discord.com/api/v10/webhooks/123456789012345678/"
        "super-secret-webhook-token?wait=true&token=query-secret"
    )

    assert route == "/api/v10/webhooks/:redacted/:redacted"
    assert "query-secret" not in route
    assert "super-secret" not in route


def test_safe_route_preserves_static_endpoint_shape_and_redacts_snowflakes():
    assert safe_route("https://discord.com/api/v10/channels/123456789012345678/messages") == (
        "/api/v10/channels/:id/messages"
    )


def test_client_span_records_allowlisted_metadata_without_full_url():
    trace_id = new_trace_id()
    span = start_client_span(
        "https://discord.com/api/v10/channels/123456789012345678?token=hidden",
        method="get",
        trace_id=trace_id,
        attempt=2,
    )

    result = finish_client_span(
        span,
        duration_ms=12.345,
        outcome="success",
        status_code=200,
        request_id="discord-request-42",
        cf_ray="ray-123",
        rate_limit_remaining="8",
        retry_after_seconds=0,
        redirect_count=1,
    )

    assert result["trace_id"] == trace_id
    assert result["method"] == "GET"
    assert result["route"] == "/api/v10/channels/:id"
    assert result["attempt"] == 2
    assert result["duration_ms"] == 12.35
    assert result["status"] == "ok"
    assert result["http_status"] == 200
    assert result["request_id"] == "discord-request-42"
    assert result["rate_limit_remaining"] == "8"
    assert "token=hidden" not in str(result)


def test_client_span_marks_rate_limits_as_errors_and_keeps_retry_metadata():
    span = start_client_span(
        "https://discord.com/api/v10/gateway",
        method="GET",
        trace_id=new_trace_id(),
        attempt=1,
    )

    result = finish_client_span(
        span,
        duration_ms=4,
        outcome="rate_limited",
        status_code=429,
        retry_after_seconds=3.25,
    )

    assert result["status"] == "error"
    assert result["outcome"] == "rate_limited"
    assert result["retry_after_seconds"] == 3.25
