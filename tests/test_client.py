import httpx
import pytest

from discord_api_trace.client import ApiClient, SourceError


def test_client_sends_conditional_headers_and_returns_304():
    seen = {}

    def handler(request):
        seen.update(dict(request.headers))
        return httpx.Response(304, headers={"ETag": '"new-etag"'})

    with ApiClient(transport=httpx.MockTransport(handler)) as client:
        body, result = client.get_text("https://example.test/feed", etag='"old-etag"')

    assert body is None
    assert result.not_modified is True
    assert result.etag == '"new-etag"'
    assert seen["if-none-match"] == '"old-etag"'


def test_client_surfaces_github_rate_limit_without_retrying():
    calls = 0

    def handler(_request):
        nonlocal calls
        calls += 1
        return httpx.Response(403, headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "123456"})

    with ApiClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(SourceError, match="rate limit reached"):
            client.get("https://api.github.com/repos/example/example/commits")

    assert calls == 1


def test_client_retries_transient_server_error():
    calls = 0

    def handler(_request):
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(503, text="temporarily unavailable")
        return httpx.Response(200, text="ok")

    with ApiClient(retries=1, transport=httpx.MockTransport(handler)) as client:
        result = client.get_text("https://example.test/feed")[0]

    assert result == "ok"
    assert calls == 2
