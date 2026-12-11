"""HTTP client with conditional requests, bounded retries, and useful diagnostics."""

from __future__ import annotations

import email.utils
import json
import logging
import os
import time
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

import httpx

from . import __version__
from .tls import create_verified_ssl_context
from .dns import is_dns_resolution_error, is_retryable_dns_error
from .tls import is_certificate_verification_error
from .models import FetchResult

logger = logging.getLogger("discord_api_trace.http")


class SourceError(RuntimeError):
    """An upstream source could not be fetched or decoded."""


def _retry_after_seconds(response: httpx.Response) -> float | None:
    value = response.headers.get("Retry-After")
    if value:
        try:
            return max(0.0, float(value))
        except ValueError:
            try:
                retry_at = email.utils.parsedate_to_datetime(value)
                if retry_at.tzinfo is None:
                    retry_at = retry_at.replace(tzinfo=timezone.utc)
                return max(0.0, (retry_at - datetime.now(timezone.utc)).total_seconds())
            except (TypeError, ValueError, OverflowError):
                pass

    if response.status_code == 429:
        try:
            body = response.json()
            if isinstance(body, dict) and isinstance(body.get("retry_after"), (int, float)):
                return max(0.0, float(body["retry_after"]))
        except ValueError:
            pass
    return None


class ApiClient:
    def __init__(
        self,
        timeout: float = 25.0,
        retries: int = 2,
        transport: httpx.BaseTransport | None = None,
        max_retry_after: float = 20.0,
        github_token: str | None = None,
    ) -> None:
        if timeout <= 0:
            raise ValueError("timeout must be greater than zero")
        if retries < 0:
            raise ValueError("retries cannot be negative")
        self.retries = retries
        self.max_retry_after = max(0.0, max_retry_after)
        self.github_token = github_token if github_token is not None else os.environ.get("GITHUB_TOKEN")
        self._client = httpx.Client(
            timeout=httpx.Timeout(timeout),
            follow_redirects=True,
            trust_env=True,
            verify=create_verified_ssl_context(),
            transport=transport,
            headers={
                "User-Agent": f"discord-api-trace/{__version__} (+https://github.com/flashhez777/discord-api-trace)",
                "Accept": "application/vnd.github+json, application/json, text/plain;q=0.9, */*;q=0.8",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "ApiClient":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def get(
        self,
        url: str,
        etag: str | None = None,
        last_modified: str | None = None,
    ) -> FetchResult:
        headers: dict[str, str] = {}
        if etag:
            headers["If-None-Match"] = etag
        if last_modified:
            headers["If-Modified-Since"] = last_modified
        # The optional GitHub credential is never sent to raw.githubusercontent.com,
        # Discord, or arbitrary hosts. It is also deliberately excluded from logs.
        if self.github_token and urlsplit(url).hostname == "api.github.com":
            headers["Authorization"] = f"Bearer {self.github_token}"

        for attempt in range(self.retries + 1):
            started = time.monotonic()
            try:
                response = self._client.get(url, headers=headers)
                elapsed = time.monotonic() - started
                if response.status_code == 304:
                    logger.debug("HTTP 304 not modified: %s (%.3fs)", url, elapsed)
                    return FetchResult(
                        body=None,
                        etag=response.headers.get("ETag") or etag,
                        last_modified=response.headers.get("Last-Modified") or last_modified,
                        not_modified=True,
                    )

                if response.status_code == 403 and response.headers.get("X-RateLimit-Remaining") == "0":
                    reset = response.headers.get("X-RateLimit-Reset", "unknown")
                    raise SourceError(f"GitHub API rate limit reached; reset epoch: {reset}.")

                if response.status_code in (403, 429):
                    retry_after = _retry_after_seconds(response)
                    can_retry = attempt < self.retries and retry_after is not None
                    if can_retry and retry_after <= self.max_retry_after:
                        logger.warning(
                            "Upstream rate limit for %s; retrying in %.2fs (attempt %d/%d)",
                            url,
                            retry_after,
                            attempt + 1,
                            self.retries,
                        )
                        time.sleep(retry_after)
                        continue
                    detail = (
                        f"Retry-After: {retry_after:.2f}s"
                        if retry_after is not None
                        else "retry delay unavailable"
                    )
                    raise SourceError(
                        f"HTTP {response.status_code} rate limit while fetching {url} ({detail})."
                    )

                if response.status_code >= 500 and attempt < self.retries:
                    delay = min(0.5 * (2**attempt), 8.0)
                    logger.warning(
                        "HTTP %d from %s; retrying in %.2fs (attempt %d/%d)",
                        response.status_code,
                        url,
                        delay,
                        attempt + 1,
                        self.retries,
                    )
                    time.sleep(delay)
                    continue

                response.raise_for_status()
                logger.debug(
                    "HTTP %d from %s (%.3fs, %d bytes)",
                    response.status_code,
                    url,
                    elapsed,
                    len(response.content),
                )
                return FetchResult(
                    body=response.content,
                    etag=response.headers.get("ETag"),
                    last_modified=response.headers.get("Last-Modified"),
                )
            except httpx.RequestError as exc:
                certificate_failure = is_certificate_verification_error(exc)
                dns_failure = is_dns_resolution_error(exc)
                if certificate_failure:
                    detail = (
                        "TLS certificate verification failed: install the verified issuing root CA "
                        "in the operating-system trust store or configure SSL_CERT_FILE/"
                        "DISCORD_API_TRACE_CA_FILE with its approved PEM CA bundle. "
                        "Do not disable certificate or hostname verification."
                    )
                elif dns_failure:
                    detail = (
                        "DNS name resolution failed. Windows error 11001 is WSAHOST_NOT_FOUND; "
                        "check the active DNS server/VPN policy and run ipconfig /flushdns."
                    )
                else:
                    detail = f"{type(exc).__name__}: {exc}"

                permanent_dns_failure = dns_failure and not is_retryable_dns_error(exc)
                if attempt >= self.retries or certificate_failure or permanent_dns_failure:
                    logger.error("Network failure fetching %s: %s", url, detail)
                    raise SourceError(f"Network error while fetching {url}: {detail}") from exc
                delay = min(0.5 * (2**attempt), 8.0)
                logger.warning(
                    "Network error fetching %s; retrying in %.2fs (attempt %d/%d): %s",
                    url,
                    delay,
                    attempt + 1,
                    self.retries,
                    exc,
                )
                time.sleep(delay)
            except httpx.HTTPStatusError as exc:
                status = exc.response.status_code
                body = exc.response.text[:300].replace("\n", " ")
                logger.error("HTTP %d from %s: %s", status, url, body)
                raise SourceError(f"HTTP {status} while fetching {url}: {body}") from exc

        raise SourceError(f"Unable to fetch {url}")

    def get_text(
        self,
        url: str,
        etag: str | None = None,
        last_modified: str | None = None,
    ) -> tuple[str | None, FetchResult]:
        result = self.get(url, etag=etag, last_modified=last_modified)
        if result.not_modified:
            return None, result
        assert isinstance(result.body, bytes)
        try:
            return result.body.decode("utf-8-sig"), result
        except UnicodeDecodeError as exc:
            raise SourceError(f"Upstream response from {url} was not valid UTF-8") from exc

    def get_json(
        self,
        url: str,
        etag: str | None = None,
        last_modified: str | None = None,
    ) -> tuple[Any | None, FetchResult]:
        result = self.get(url, etag=etag, last_modified=last_modified)
        if result.not_modified:
            return None, result
        assert isinstance(result.body, bytes)
        try:
            return json.loads(result.body.decode("utf-8-sig")), result
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise SourceError(f"Upstream response from {url} was not valid JSON: {exc}") from exc
