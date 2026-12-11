"""GitHub App device authorization and read-only community checks.

The device flow is designed for desktop and CLI clients. Access and device
codes are held in memory only and are never written to the telemetry store.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import time
from typing import Callable
from urllib.parse import urlsplit

import httpx


DEVICE_CODE_URL = "https://github.com/login/device/code"
ACCESS_TOKEN_URL = "https://github.com/login/oauth/access_token"
DEVICE_VERIFICATION_URL = "https://github.com/login/device"
GITHUB_API_URL = "https://api.github.com"
GITHUB_API_VERSION = "2026-03-10"

REPOSITORY_OWNER = "flashhez777"
REPOSITORY_NAME = "discord-api-trace"
REPOSITORY_ID = "1490786436"
MAINTAINER_LOGIN = "flashhez777"
DEVICE_GRANT_TYPE = "urn:ietf:params:oauth:grant-type:device_code"


class GitHubAuthError(RuntimeError):
    """Raised when GitHub authorization or a required status check fails."""


@dataclass(frozen=True)
class DeviceAuthorization:
    """Short-lived GitHub device authorization data."""

    device_code: str = field(repr=False)
    user_code: str
    verification_uri: str
    expires_in: int
    interval: int


@dataclass(frozen=True)
class CommunityStatus:
    """Read-only result of the repository-star and maintainer-follow checks."""

    login: str
    repository_starred: bool
    maintainer_followed: bool
    repository_star_exempt: bool = False
    maintainer_follow_exempt: bool = False

    @property
    def complete(self) -> bool:
        return self.repository_starred and self.maintainer_followed


def _json_object(response: httpx.Response, operation: str) -> dict[str, object]:
    if not 200 <= response.status_code < 300:
        raise GitHubAuthError(f"{operation} failed with HTTP {response.status_code}.")
    try:
        payload = response.json()
    except ValueError as exc:
        raise GitHubAuthError(f"{operation} returned invalid JSON.") from exc
    if not isinstance(payload, dict):
        raise GitHubAuthError(f"{operation} returned an unexpected response.")
    return payload


def request_device_authorization(
    client: httpx.Client,
    client_id: str,
) -> DeviceAuthorization:
    """Request a GitHub App device code using its public Client ID."""
    if not isinstance(client_id, str) or not client_id.strip() or len(client_id) > 128:
        raise GitHubAuthError(
            "A GitHub App Client ID is required. Set "
            "DISCORD_API_TRACE_GITHUB_CLIENT_ID or pass --client-id."
        )

    try:
        response = client.post(
            DEVICE_CODE_URL,
            data={"client_id": client_id.strip()},
            headers={"Accept": "application/json"},
        )
    except httpx.HTTPError as exc:
        raise GitHubAuthError("Could not contact GitHub to start device authorization.") from exc

    payload = _json_object(response, "GitHub device authorization")
    device_code = payload.get("device_code")
    user_code = payload.get("user_code")
    verification_uri = payload.get("verification_uri", DEVICE_VERIFICATION_URL)

    if not isinstance(device_code, str) or not device_code or len(device_code) > 512:
        raise GitHubAuthError("GitHub did not return a valid device code.")
    if (
        not isinstance(user_code, str)
        or not user_code
        or len(user_code) > 32
        or not user_code.isascii()
        or not all(char.isalnum() or char == "-" for char in user_code)
    ):
        raise GitHubAuthError("GitHub did not return a valid user verification code.")
    if not isinstance(verification_uri, str):
        raise GitHubAuthError("GitHub returned an invalid verification URL.")

    parsed = urlsplit(verification_uri)
    if (
        parsed.scheme != "https"
        or parsed.netloc.casefold() != "github.com"
        or parsed.path != "/login/device"
        or parsed.query
        or parsed.fragment
    ):
        raise GitHubAuthError("GitHub returned an unexpected device verification URL.")

    try:
        expires_in = int(payload.get("expires_in", 900))
        interval = int(payload.get("interval", 5))
    except (TypeError, ValueError) as exc:
        raise GitHubAuthError("GitHub returned invalid device authorization timing values.") from exc
    if not 60 <= expires_in <= 3600:
        raise GitHubAuthError("GitHub returned an unsupported device-code expiry interval.")
    if not 1 <= interval <= 60:
        raise GitHubAuthError("GitHub returned an unsupported device-code polling interval.")

    return DeviceAuthorization(
        device_code=device_code,
        user_code=user_code,
        verification_uri=verification_uri,
        expires_in=expires_in,
        interval=interval,
    )


def poll_for_access_token(
    client: httpx.Client,
    client_id: str,
    device: DeviceAuthorization,
    *,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
) -> str:
    """Poll GitHub's device endpoint, respecting pending and slow-down responses."""
    interval = device.interval
    deadline = monotonic() + device.expires_in

    while True:
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise GitHubAuthError("GitHub device authorization expired. Start the login again.")

        sleep(min(float(interval), remaining))
        if monotonic() >= deadline:
            raise GitHubAuthError("GitHub device authorization expired. Start the login again.")

        try:
            response = client.post(
                ACCESS_TOKEN_URL,
                data={
                    "client_id": client_id,
                    "device_code": device.device_code,
                    "grant_type": DEVICE_GRANT_TYPE,
                    "repository_id": REPOSITORY_ID,
                },
                headers={"Accept": "application/json"},
            )
        except httpx.HTTPError:
            interval = min(interval + 5, 60)
            continue

        if response.status_code in (429, 500, 502, 503, 504):
            interval = min(interval + 5, 60)
            continue

        payload = _json_object(response, "GitHub access-token exchange")
        error = payload.get("error")
        if error == "authorization_pending":
            continue
        if error == "slow_down":
            try:
                server_interval = int(payload.get("interval", interval + 5))
            except (TypeError, ValueError):
                server_interval = interval + 5
            interval = min(max(interval + 5, server_interval), 60)
            continue
        if error in ("expired_token", "token_expired"):
            raise GitHubAuthError("GitHub device authorization expired. Start the login again.")
        if error == "access_denied":
            raise GitHubAuthError("GitHub authorization was cancelled.")
        if error == "device_flow_disabled":
            raise GitHubAuthError(
                "Device Flow is disabled for this GitHub App. Enable it in the app settings."
            )
        if error:
            safe_error = str(error).replace("_", " ")
            raise GitHubAuthError(f"GitHub authorization failed: {safe_error}.")

        access_token = payload.get("access_token")
        token_type = payload.get("token_type", "bearer")
        if (
            not isinstance(access_token, str)
            or not access_token
            or len(access_token) > 8192
            or not isinstance(token_type, str)
            or token_type.casefold() != "bearer"
        ):
            raise GitHubAuthError("GitHub did not return a valid bearer access token.")
        return access_token


def _api_headers(access_token: str) -> dict[str, str]:
    if not isinstance(access_token, str) or not access_token:
        raise GitHubAuthError("A GitHub access token is required for community checks.")
    return {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {access_token}",
        "X-GitHub-Api-Version": GITHUB_API_VERSION,
        "User-Agent": "discord-api-trace",
    }


def _check_star(
    client: httpx.Client,
    headers: dict[str, str],
    repository_owner: str,
    repository_name: str,
) -> bool:
    url = f"{GITHUB_API_URL}/user/starred/{repository_owner}/{repository_name}"
    try:
        response = client.get(url, headers=headers)
    except httpx.HTTPError as exc:
        raise GitHubAuthError("Could not verify the repository-star status.") from exc

    if response.status_code == 204:
        return True
    if response.status_code == 404:
        return False
    if response.status_code == 401:
        raise GitHubAuthError("GitHub authorization expired or was revoked. Run the login again.")
    if response.status_code == 403:
        raise GitHubAuthError(
            "GitHub denied the star-status check. Configure Metadata (repository, read) and "
            "Starring (account, read) permissions for the GitHub App."
        )
    raise GitHubAuthError(
        f"GitHub could not verify the repository-star status (HTTP {response.status_code})."
    )


def _check_follow(
    client: httpx.Client,
    headers: dict[str, str],
    login: str,
    maintainer_login: str,
) -> bool:
    # This public relationship endpoint mirrors BadgeMaxxer's read-only check.
    url = f"{GITHUB_API_URL}/users/{login}/following/{maintainer_login}"
    try:
        response = client.get(url, headers=headers)
    except httpx.HTTPError as exc:
        raise GitHubAuthError("Could not verify the maintainer-follow status.") from exc

    if response.status_code == 204:
        return True
    if response.status_code == 404:
        return False
    if response.status_code == 401:
        raise GitHubAuthError("GitHub authorization expired or was revoked. Run the login again.")
    if response.status_code == 403:
        raise GitHubAuthError("GitHub rate-limited the maintainer-follow check. Try again later.")
    raise GitHubAuthError(
        f"GitHub could not verify the maintainer-follow status (HTTP {response.status_code})."
    )


def check_community_status(
    client: httpx.Client,
    access_token: str,
    *,
    repository_owner: str = REPOSITORY_OWNER,
    repository_name: str = REPOSITORY_NAME,
    maintainer_login: str = MAINTAINER_LOGIN,
) -> CommunityStatus:
    """Identify the signed-in user and check the requested public GitHub relationships."""
    headers = _api_headers(access_token)
    try:
        profile_response = client.get(f"{GITHUB_API_URL}/user", headers=headers)
    except httpx.HTTPError as exc:
        raise GitHubAuthError("Could not retrieve the authorized GitHub profile.") from exc

    profile = _json_object(profile_response, "GitHub profile lookup")
    login = profile.get("login")
    if not isinstance(login, str) or not login.strip() or len(login) > 39:
        raise GitHubAuthError("GitHub returned an invalid authenticated-user profile.")

    # GitHub does not let an account star its own repository or follow itself.
    # Treat those self-referential checks as exempt so the repository owner can
    # run the tool without being blocked by an action GitHub itself disallows.
    repository_star_exempt = login.casefold() == repository_owner.casefold()
    maintainer_follow_exempt = login.casefold() == maintainer_login.casefold()
    starred = (
        True
        if repository_star_exempt
        else _check_star(client, headers, repository_owner, repository_name)
    )
    followed = (
        True
        if maintainer_follow_exempt
        else _check_follow(client, headers, login, maintainer_login)
    )
    return CommunityStatus(
        login=login,
        repository_starred=starred,
        maintainer_followed=followed,
        repository_star_exempt=repository_star_exempt,
        maintainer_follow_exempt=maintainer_follow_exempt,
    )
