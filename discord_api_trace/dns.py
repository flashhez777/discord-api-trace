"""Shared, bounded operating-system DNS resolution.

All hostname lookups use AF_UNSPEC so Windows can resolve A and AAAA records
in one resolver call. Transient resolver failures receive a small retry budget;
permanent name errors are returned immediately.
"""
from __future__ import annotations

import socket
import time
from typing import Any, Callable

DNS_RESOLUTION_MAX_ATTEMPTS = 5
DNS_RESOLUTION_RETRY_DELAYS = (0.2, 0.4, 0.8, 1.2)


def exception_chain(exc: BaseException) -> list[BaseException]:
    """Return an exception and its cause/context chain without looping."""
    chain: list[BaseException] = []
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen and len(chain) < 12:
        chain.append(current)
        seen.add(id(current))
        current = current.__cause__ if current.__cause__ is not None else current.__context__
    return chain


def is_dns_resolution_error(exc: BaseException) -> bool:
    """Recognize OS resolver failures even when wrapped by a transport library."""
    if any(isinstance(item, socket.gaierror) for item in exception_chain(exc)):
        return True
    for item in exception_chain(exc):
        message = str(item).casefold()
        if any(marker in message for marker in (
            "getaddrinfo failed",
            "temporary failure in name resolution",
            "name or service not known",
            "nodename nor servname provided",
            "wsa host not found",
            "wsahost_not_found",
        )):
            return True
    return False


def is_retryable_dns_error(exc: BaseException) -> bool:
    """Identify transient DNS errors, including Windows WSAHOST_NOT_FOUND 11001."""
    for item in exception_chain(exc):
        if getattr(item, "winerror", None) in (11001, 11002):
            return True
        if isinstance(item, socket.gaierror) and item.errno in (
            getattr(socket, "EAI_AGAIN", object()),
            11001,
            11002,
        ):
            return True
        message = str(item).casefold()
        if (
            "temporary failure in name resolution" in message
            or ("temporary failure" in message and "name resolution" in message)
            or "getaddrinfo failed" in message
            or "wsa host not found" in message
            or "wsahost_not_found" in message
        ):
            return True
    return False


def resolve_address_info(
    host: str,
    port: int,
    *,
    socktype: int = socket.SOCK_STREAM,
    resolver: Callable[..., Any] | None = None,
) -> tuple[list[tuple[Any, ...]], float, OSError | None, int]:
    """Resolve all address families in one AF_UNSPEC call with bounded retries.

    The return value contains getaddrinfo records, elapsed milliseconds, the
    final resolver exception (if any), and the number of attempts performed.
    An empty record list without an exception means the resolver returned no
    usable addresses.
    """
    resolve = resolver or socket.getaddrinfo
    started = time.perf_counter()
    last_error: OSError | None = None
    attempts = 0

    for attempt in range(DNS_RESOLUTION_MAX_ATTEMPTS):
        attempts = attempt + 1
        try:
            answers = resolve(host, port, socket.AF_UNSPEC, socktype)
            records = [item for item in (answers or []) if item and len(item) >= 5 and item[4]]
            return records, round((time.perf_counter() - started) * 1000, 2), None, attempts
        except OSError as exc:
            last_error = exc
            if attempt >= DNS_RESOLUTION_MAX_ATTEMPTS - 1 or not is_retryable_dns_error(exc):
                break
            time.sleep(DNS_RESOLUTION_RETRY_DELAYS[attempt])

    return [], round((time.perf_counter() - started) * 1000, 2), last_error, attempts
