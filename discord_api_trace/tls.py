"""Verified TLS contexts and additional CA configuration shared by all transports."""
from __future__ import annotations

import os
import ssl
from pathlib import Path
from typing import Any

CA_FILE_ENV_VARS = ("SSL_CERT_FILE", "DISCORD_API_TRACE_CA_FILE")
CA_DIR_ENV_VARS = ("SSL_CERT_DIR",)


def _configured_ca_locations() -> list[tuple[str, Path, str]]:
    """Return configured additional CA locations, with environment expansion."""
    locations: list[tuple[str, Path, str]] = []
    seen: set[str] = set()
    for env_name, kind in (
        *((name, "file") for name in CA_FILE_ENV_VARS),
        *((name, "directory") for name in CA_DIR_ENV_VARS),
    ):
        raw = os.environ.get(env_name, "").strip()
        if not raw:
            continue
        path = Path(os.path.expandvars(raw)).expanduser()
        key = os.path.normcase(os.path.abspath(path))
        if key in seen:
            continue
        seen.add(key)
        locations.append((env_name, path, kind))
    return locations


def create_verified_ssl_context() -> ssl.SSLContext:
    """Create a hostname-verified TLS context using the native OS CA store.

    truststore uses Windows CryptoAPI, macOS Security.framework, and the system
    OpenSSL trust configuration on Linux. Approved custom CA files/directories
    are additive to the OS store and never turn off certificate verification.
    """
    import truststore

    context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.verify_mode = ssl.CERT_REQUIRED
    context.check_hostname = True

    for env_name, path, kind in _configured_ca_locations():
        valid_location = path.is_file() if kind == "file" else path.is_dir()
        if not valid_location:
            expected = "PEM CA bundle file" if kind == "file" else "OpenSSL-hashed CA directory"
            raise ValueError(
                f"{env_name} is configured but does not point to an existing {expected}. "
                "TLS certificate verification remains enabled."
            )
        try:
            if kind == "file":
                context.load_verify_locations(cafile=str(path))
            else:
                context.load_verify_locations(capath=str(path))
        except (OSError, ssl.SSLError) as exc:
            raise ValueError(
                f"{env_name} could not be loaded as an additional trusted CA location. "
                "Check that it contains valid CA certificates; TLS verification remains enabled."
            ) from exc

    return context


def tls_trust_configuration_summary() -> dict[str, Any]:
    """Describe configured CA sources without exposing private filesystem paths."""
    sources: dict[str, dict[str, bool]] = {}
    for env_name, kind in (
        *((name, "file") for name in CA_FILE_ENV_VARS),
        *((name, "directory") for name in CA_DIR_ENV_VARS),
    ):
        raw = os.environ.get(env_name, "").strip()
        if not raw:
            sources[env_name] = {"configured": False, "available": False}
            continue
        path = Path(os.path.expandvars(raw)).expanduser()
        available = path.is_file() if kind == "file" else path.is_dir()
        sources[env_name] = {"configured": True, "available": available}
    return {
        "verification": "required",
        "system_trust_store": True,
        "additional_ca_sources": sources,
    }
