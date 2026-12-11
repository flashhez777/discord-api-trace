from __future__ import annotations

import httpx
import pytest
from urllib.parse import parse_qs

from discord_api_trace.github_auth import (
    ACCESS_TOKEN_URL,
    DEVICE_CODE_URL,
    DEVICE_GRANT_TYPE,
    GitHubAuthError,
    check_community_status,
    poll_for_access_token,
    request_device_authorization,
)
from discord_api_trace.github_auth import DeviceAuthorization


def _client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_device_authorization_requests_code_and_validates_github_url():
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["body"] = request.read().decode()
        return httpx.Response(
            200,
            json={
                "device_code": "private-device-code",
                "user_code": "ABCD-EFGH",
                "verification_uri": "https://github.com/login/device",
                "expires_in": 900,
                "interval": 5,
            },
        )

    with _client(handler) as client:
        device = request_device_authorization(client, "Iv23exampleClientId")

    assert seen["url"] == DEVICE_CODE_URL
    assert "client_id=Iv23exampleClientId" in seen["body"]
    assert device.user_code == "ABCD-EFGH"
    assert device.verification_uri == "https://github.com/login/device"
    assert device.expires_in == 900
    assert device.interval == 5
    assert "private-device-code" not in repr(device)


def test_device_authorization_rejects_non_github_verification_urls():
    with _client(
        lambda _request: httpx.Response(
            200,
            json={
                "device_code": "private-device-code",
                "user_code": "ABCD-EFGH",
                "verification_uri": "https://example.invalid/login/device",
                "expires_in": 900,
                "interval": 5,
            },
        )
    ) as client:
        with pytest.raises(GitHubAuthError, match="unexpected device verification URL"):
            request_device_authorization(client, "Iv23exampleClientId")


def test_device_authorization_rejects_empty_client_id():
    with _client(lambda _request: pytest.fail("network must not be used")) as client:
        with pytest.raises(GitHubAuthError, match="Client ID is required"):
            request_device_authorization(client, " ")


def test_polling_honors_pending_slow_down_and_returns_bearer_token():
    responses = iter(
        [
            {"error": "authorization_pending"},
            {"error": "slow_down", "interval": 7},
            {"access_token": "ghu_example-token", "token_type": "bearer"},
        ]
    )
    waits = []

    def handler(request):
        assert str(request.url) == ACCESS_TOKEN_URL
        body = parse_qs(request.read().decode())
        assert body["grant_type"] == [DEVICE_GRANT_TYPE]
        assert body["device_code"] == ["private-device-code"]
        assert body["repository_id"] == ["1490786436"]
        return httpx.Response(200, json=next(responses))

    clock = [0.0]

    def sleep(seconds):
        waits.append(seconds)
        clock[0] += seconds

    device = DeviceAuthorization(
        device_code="private-device-code",
        user_code="ABCD-EFGH",
        verification_uri="https://github.com/login/device",
        expires_in=60,
        interval=2,
    )
    with _client(handler) as client:
        token = poll_for_access_token(
            client,
            "Iv23exampleClientId",
            device,
            sleep=sleep,
            monotonic=lambda: clock[0],
        )

    assert token == "ghu_example-token"
    assert waits == [2.0, 2.0, 7.0]


def test_polling_honors_http_429_retry():
    statuses = iter([429, 200])
    waits = []
    clock = [0.0]

    def handler(_request):
        status = next(statuses)
        if status == 429:
            return httpx.Response(429, json={"message": "rate limited"})
        return httpx.Response(200, json={"access_token": "ghu_token", "token_type": "bearer"})

    def sleep(seconds):
        waits.append(seconds)
        clock[0] += seconds

    device = DeviceAuthorization(
        device_code="private-device-code",
        user_code="ABCD-EFGH",
        verification_uri="https://github.com/login/device",
        expires_in=60,
        interval=2,
    )
    with _client(handler) as client:
        token = poll_for_access_token(
            client, "client-id", device, sleep=sleep, monotonic=lambda: clock[0]
        )

    assert token == "ghu_token"
    assert waits == [2.0, 7.0]


def test_polling_stops_when_user_denies_authorization():
    device = DeviceAuthorization(
        device_code="private-device-code",
        user_code="ABCD-EFGH",
        verification_uri="https://github.com/login/device",
        expires_in=60,
        interval=1,
    )
    with _client(lambda _request: httpx.Response(200, json={"error": "access_denied"})) as client:
        with pytest.raises(GitHubAuthError, match="cancelled"):
            poll_for_access_token(
                client, "Iv23exampleClientId", device, sleep=lambda _seconds: None
            )


def test_community_status_checks_star_and_follow_using_get_only():
    calls = []

    def handler(request):
        calls.append((request.method, request.url.path))
        if request.url.path == "/user":
            return httpx.Response(200, json={"login": "test-user"})
        if request.url.path == "/user/starred/flashhez777/discord-api-trace":
            return httpx.Response(204)
        if request.url.path == "/users/test-user/following/flashhez777":
            return httpx.Response(404)
        raise AssertionError(f"Unexpected endpoint: {request.url}")

    with _client(handler) as client:
        status = check_community_status(client, "ghu_example-token")

    assert status.login == "test-user"
    assert status.repository_starred is True
    assert status.maintainer_followed is False
    assert status.complete is False
    assert all(method == "GET" for method, _path in calls)


def test_community_status_reports_both_requirements_satisfied():
    def handler(request):
        if request.url.path == "/user":
            return httpx.Response(200, json={"login": "test-user"})
        if request.url.path == "/user/starred/flashhez777/discord-api-trace":
            return httpx.Response(204)
        if request.url.path == "/users/test-user/following/flashhez777":
            return httpx.Response(204)
        raise AssertionError(f"Unexpected endpoint: {request.url}")

    with _client(handler) as client:
        status = check_community_status(client, "ghu_example-token")

    assert status.complete is True


def test_community_status_surfaces_missing_star_permissions():
    def handler(request):
        if request.url.path == "/user":
            return httpx.Response(200, json={"login": "test-user"})
        return httpx.Response(403)

    with _client(handler) as client:
        with pytest.raises(GitHubAuthError, match="Metadata"):
            check_community_status(client, "ghu_example-token")



def test_repository_owner_still_gets_star_checked_but_self_follow_is_exempt():
    calls = []

    def handler(request):
        calls.append(request.url.path)
        if request.url.path == "/user":
            return httpx.Response(200, json={"login": "FLASHHEZ777"})
        if request.url.path == "/user/starred/flashhez777/discord-api-trace":
            return httpx.Response(204)
        raise AssertionError("The maintainer must not be queried as following themselves")

    with _client(handler) as client:
        status = check_community_status(client, "ghu_example-token")

    assert status.login == "FLASHHEZ777"
    assert status.repository_starred is True
    assert status.maintainer_followed is True
    assert status.maintainer_follow_exempt is True
    assert status.complete is True
    assert calls == ["/user", "/user/starred/flashhez777/discord-api-trace"]



def test_polling_honors_server_slow_down_interval_above_sixty_seconds():
    responses = iter(
        [
            {"error": "slow_down", "interval": 75},
            {"access_token": "ghu_delayed-token", "token_type": "bearer"},
        ]
    )
    waits = []
    clock = [0.0]

    def handler(_request):
        return httpx.Response(200, json=next(responses))

    def sleep(seconds):
        waits.append(seconds)
        clock[0] += seconds

    device = DeviceAuthorization(
        device_code="private-device-code",
        user_code="ABCD-EFGH",
        verification_uri="https://github.com/login/device",
        expires_in=120,
        interval=5,
    )
    with _client(handler) as client:
        token = poll_for_access_token(
            client, "client-id", device, sleep=sleep, monotonic=lambda: clock[0]
        )

    assert token == "ghu_delayed-token"
    assert waits == [5.0, 75.0]
