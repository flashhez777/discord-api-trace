"""Small HTTP client with conditional GETs and conservative retry behavior."""

from __future__ import annotations

import time
from typing import Any

import httpx

from .models import FetchResult


class SourceError(RuntimeError):
    """An upstream source could not be fetched or decoded."""


class ApiClient:
    def __init__(self, timeout: float = 25.0, retries: int = 2, transport: httpx.BaseTransport | None = None) -> None:
        self.retries = retries
        self._client = httpx.Client(
            timeout=httpx.Timeout(timeout),
            follow_redirects=True,
            transport=transport,
            headers={
                "User-Agent": "discord-api-trace/0.0.1 (+https://github.com/flashhez777/discord-api-trace)",
                "Accept": "application/vnd.github+json, text/plain;q=0.9, */*;q=0.8",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "ApiClient":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def get(self, url: str, etag: str | None = None, last_modified: str | None = None) -> FetchResult:
        headers: dict[str, str] = {}
        if etag:
            headers["If-None-Match"] = etag
        if last_modified:
            headers["If-Modified-Since"] = last_modified

        for attempt in range(self.retries + 1):
            try:
                response = self._client.get(url, headers=headers)
                if response.status_code == 304:
                    return FetchResult(
                        body=None,
                        etag=response.headers.get("ETag") or etag,
                        last_modified=response.headers.get("Last-Modified") or last_modified,
                        not_modified=True,
                    )
                if response.status_code == 429:
                    retry_after = response.headers.get("Retry-After", "")
                    raise SourceError(f"{url} rate-limited the tracker (Retry-After: {retry_after or 'unknown'}).")
                if response.status_code == 403 and response.headers.get("X-RateLimit-Remaining") == "0":
                    reset = response.headers.get("X-RateLimit-Reset", "unknown")
                    raise SourceError(f"GitHub API rate limit reached; reset epoch: {reset}.")
                if response.status_code >= 500 and attempt < self.retries:
                    time.sleep(0.5 * (2**attempt))
                    continue
                response.raise_for_status()
                return FetchResult(
                    body=response.content,
                    etag=response.headers.get("ETag"),
                    last_modified=response.headers.get("Last-Modified"),
                )
            except httpx.RequestError as exc:
                if attempt >= self.retries:
                    raise SourceError(f"Network error while fetching {url}: {exc}") from exc
                time.sleep(0.5 * (2**attempt))
            except httpx.HTTPStatusError as exc:
                status = exc.response.status_code
                body = exc.response.text[:300]
                raise SourceError(f"HTTP {status} while fetching {url}: {body}") from exc
        raise SourceError(f"Unable to fetch {url}")

    def get_text(self, url: str, etag: str | None = None, last_modified: str | None = None) -> tuple[str | None, FetchResult]:
        result = self.get(url, etag=etag, last_modified=last_modified)
        if result.not_modified:
            return None, result
        assert isinstance(result.body, bytes)
        try:
            return result.body.decode("utf-8"), result
        except UnicodeDecodeError as exc:
            raise SourceError(f"Upstream response from {url} was not valid UTF-8") from exc

    def get_json(self, url: str, etag: str | None = None, last_modified: str | None = None) -> tuple[Any | None, FetchResult]:
        result = self.get(url, etag=etag, last_modified=last_modified)
        if result.not_modified:
            return None, result
        assert isinstance(result.body, bytes)
        try:
            return httpx.Response(200, content=result.body).json(), result
        except ValueError as exc:
            raise SourceError(f"Upstream response from {url} was not valid JSON") from exc
