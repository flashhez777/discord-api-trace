import httpx
import pytest

from discord_api_trace.client import ApiClient, SourceError



def test_api_client_uses_shared_verified_ca_context(monkeypatch):
    from discord_api_trace import client as client_module

    sentinel_context = object()
    captured = {}

    class FakeHttpClient:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        def close(self):
            pass

    monkeypatch.setattr(client_module, "create_verified_ssl_context", lambda: sentinel_context)
    monkeypatch.setattr(client_module.httpx, "Client", FakeHttpClient)

    client = ApiClient()
    client.close()

    assert captured["verify"] is sentinel_context
    assert captured["trust_env"] is True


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


def test_github_token_is_only_sent_to_api_github_com():
    seen = {}

    def handler(request):
        seen[request.url.host] = request.headers.get("Authorization")
        return httpx.Response(200, json={"ok": True})

    with ApiClient(github_token="test-secret", transport=httpx.MockTransport(handler)) as client:
        client.get_json("https://api.github.com/repos/discord/discord-api-docs")
        client.get_json("https://raw.githubusercontent.com/discord/discord-api-docs/main/file.json")

    assert seen["api.github.com"] == "Bearer test-secret"
    assert seen["raw.githubusercontent.com"] is None


def test_client_surfaces_github_rate_limit_without_retrying():
    calls = 0

    def handler(_request):
        nonlocal calls
        calls += 1
        return httpx.Response(403, headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "123456"})

    with ApiClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(SourceError, match="rate limit reached"):
            client.get("https://api.github.com/repos/example/example")

    assert calls == 1



def test_api_client_fails_fast_on_certificate_verification_error():
    import ssl

    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        error = httpx.ConnectError("TLS connection failed", request=request)
        error.__cause__ = ssl.SSLCertVerificationError(
            1,
            "[SSL: CERTIFICATE_VERIFY_FAILED] self-signed certificate in certificate chain",
        )
        raise error

    with ApiClient(retries=3, transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(SourceError, match="TLS certificate verification failed"):
            client.get("https://example.test/feed")

    assert calls == 1


def test_api_client_retries_transient_windows_getaddrinfo_11001(monkeypatch):
    from discord_api_trace import client as client_module

    calls = 0
    monkeypatch.setattr(client_module.time, "sleep", lambda _seconds: None)

    def handler(request):
        nonlocal calls
        calls += 1
        if calls == 1:
            error = httpx.ConnectError("connection setup failed", request=request)
            error.__cause__ = OSError(11001, "getaddrinfo failed")
            raise error
        return httpx.Response(200, json={"ok": True}, request=request)

    with ApiClient(retries=2, transport=httpx.MockTransport(handler)) as client:
        payload, _result = client.get_json("https://example.test/feed")

    assert payload == {"ok": True}
    assert calls == 2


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


def test_client_respects_short_retry_after_on_429():
    calls = 0

    def handler(_request):
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(429, headers={"Retry-After": "0.001"})
        return httpx.Response(200, json={"ok": True})

    with ApiClient(retries=1, transport=httpx.MockTransport(handler)) as client:
        payload = client.get_json("https://example.test/api")[0]

    assert payload == {"ok": True}
    assert calls == 2


def test_client_rejects_invalid_json():
    with ApiClient(transport=httpx.MockTransport(lambda _request: httpx.Response(200, text="not json"))) as client:
        with pytest.raises(SourceError, match="not valid JSON"):
            client.get_json("https://example.test/api")


def test_client_validates_retry_configuration():
    with pytest.raises(ValueError, match="retries"):
        ApiClient(retries=-1)
