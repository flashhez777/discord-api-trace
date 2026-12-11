import json
import threading
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer

import httpx
import pytest

from discord_api_trace.vantage import (
    AuthenticationError,
    ReplayGuard,
    VantageHTTPServer,
    VantageStore,
    build_collector_handler,
    load_agent_keys,
    make_auth_headers,
    send_measurement,
    verify_auth,
)


SECRET = "a" * 64


def sample_payload(*, timestamp=None, host="gateway.discord.gg", target="gateway"):
    return {
        "timestamp": timestamp or datetime.now(timezone.utc).isoformat(),
        "sequence": 7,
        "target": target,
        "host": host,
        "transport": "icmp_echo",
        "status": "up",
        "rtt_ms": 18.75,
        "address": "203.0.113.5",
        "sample_packet_loss_pct": 0.0,
        "rolling": {"samples": 7, "avg_ms": 18.75, "jitter_ms": 1.5},
    }


def test_hmac_authentication_verifies_and_rejects_replayed_nonce():
    now = 1_798_890_000.0
    body = json.dumps(
        {"node_id": "eu-frankfurt-1", "region": "Frankfurt", "sample": sample_payload()},
        separators=(",", ":"),
    ).encode()
    headers = make_auth_headers(
        "eu-frankfurt-1",
        SECRET,
        body,
        now=now,
        nonce="0123456789abcdef0123456789abcdef",
    )
    guard = ReplayGuard(clock=lambda: now)

    assert verify_auth({"eu-frankfurt-1": SECRET}, headers, body, guard, now=now) == "eu-frankfurt-1"
    with pytest.raises(AuthenticationError, match="replay"):
        verify_auth({"eu-frankfurt-1": SECRET}, headers, body, guard, now=now)


def test_hmac_authentication_rejects_stale_signatures():
    now = 1_798_890_000.0
    body = b'{"ok":true}'
    headers = make_auth_headers("node-a", SECRET, body, now=now - 600)

    with pytest.raises(AuthenticationError, match="timestamp"):
        verify_auth(
            {"node-a": SECRET},
            headers,
            body,
            ReplayGuard(clock=lambda: now),
            now=now,
        )


def test_authentication_rejects_unknown_nodes_and_tampered_bodies():
    now = 1_798_890_000.0
    body = b'{"value":1}'
    headers = make_auth_headers("node-a", SECRET, body, now=now)

    with pytest.raises(AuthenticationError, match="unknown"):
        verify_auth({}, headers, body, ReplayGuard(clock=lambda: now), now=now)

    with pytest.raises(AuthenticationError, match="signature"):
        verify_auth(
            {"node-a": SECRET},
            headers,
            b'{"value":2}',
            ReplayGuard(clock=lambda: now),
            now=now,
        )


@pytest.mark.parametrize(
    ("target", "host"),
    [
        ("gateway", "gateway.discord.gg"),
        ("api", "discord.com"),
        ("web", "discord.com"),
        ("cdn", "cdn.discordapp.com"),
        ("media", "media.discordapp.net"),
        ("invites", "discord.gg"),
        ("status", "discordstatus.com"),
        ("docs", "docs.discord.com"),
    ],
)
def test_upload_validation_allows_only_expected_discord_edges(target, host):
    from discord_api_trace.vantage import normalize_upload

    envelope = {
        "node_id": "node-a",
        "region": "Frankfurt",
        "sample": sample_payload(host=host, target=target),
    }

    result = normalize_upload(envelope, authenticated_node_id="node-a")

    assert result["node_id"] == "node-a"
    assert result["region"] == "Frankfurt"
    assert result["target"] == target
    assert result["host"] == host
    assert result["transport"] == "icmp_echo"
    assert result["rtt_ms"] == 18.75


def test_upload_validation_rejects_host_mismatch_and_untrusted_destinations():
    from discord_api_trace.vantage import normalize_upload

    envelope = {
        "node_id": "node-a",
        "region": "Frankfurt",
        "sample": sample_payload(host="169.254.169.254"),
    }

    with pytest.raises(ValueError, match="host"):
        normalize_upload(envelope, authenticated_node_id="node-a")


def test_upload_validation_rejects_invalid_rtt_and_naive_timestamps():
    from discord_api_trace.vantage import normalize_upload

    payload = {
        "node_id": "node-a",
        "region": "Frankfurt",
        "sample": sample_payload(),
    }
    payload["sample"]["rtt_ms"] = float("nan")
    with pytest.raises(ValueError, match="RTT"):
        normalize_upload(payload, authenticated_node_id="node-a")

    payload["sample"] = sample_payload(timestamp="2026-12-10T07:00:00")
    with pytest.raises(ValueError, match="timezone"):
        normalize_upload(payload, authenticated_node_id="node-a")


def test_sqlite_vantage_store_bounds_retention_and_computes_per_node_rollups(tmp_path):
    store = VantageStore(tmp_path / "vantages.sqlite3", max_samples=3)
    now = datetime.now(timezone.utc)

    for index, rtt in enumerate((10.0, 20.0, 30.0, 40.0)):
        store.append_sample(
            {
                "node_id": "eu-1",
                "region": "Frankfurt",
                "timestamp": (now.replace(microsecond=0)).isoformat(),
                "sequence": index + 1,
                "target": "gateway",
                "host": "gateway.discord.gg",
                "transport": "icmp_echo",
                "status": "up",
                "rtt_ms": rtt,
                "address": "203.0.113.5",
                "packet_loss_pct": 0.0,
            }
        )

    rows = store.list_samples(hours=24)
    assert len(rows) == 3
    assert {row["node_id"] for row in rows} == {"eu-1"}

    summaries = store.summaries(hours=24)
    assert len(summaries) == 1
    summary = summaries[0]
    assert summary["node_id"] == "eu-1"
    assert summary["region"] == "Frankfurt"
    assert summary["target"] == "gateway"
    assert summary["samples"] == 3
    assert summary["successful_samples"] == 3
    assert summary["availability_pct"] == 100.0
    assert summary["rtt_avg_ms"] == 30.0
    assert summary["rtt_p50_ms"] == 30.0



def test_send_measurement_uses_shared_verified_ca_context_for_https(monkeypatch):
    from discord_api_trace import vantage

    sentinel_context = object()
    captured = {}

    class FakeResponse:
        status_code = 201

        def json(self):
            return {"accepted": True, "id": 7, "node_id": "node-a"}

    def fake_post(url, **kwargs):
        captured["url"] = url
        captured.update(kwargs)
        return FakeResponse()

    monkeypatch.setattr(vantage, "create_verified_ssl_context", lambda: sentinel_context)
    monkeypatch.setattr(vantage.httpx, "post", fake_post)

    result = send_measurement(
        sample_payload(),
        collector_url="https://monitor.example.net",
        node_id="node-a",
        region="Frankfurt",
        secret=SECRET,
    )

    assert result["accepted"] is True
    assert captured["verify"] is sentinel_context
    assert captured["trust_env"] is True
    assert captured["follow_redirects"] is False


def test_send_measurement_requires_tls_for_non_loopback_collectors():
    with pytest.raises(ValueError, match="HTTPS"):
        send_measurement(
            sample_payload(),
            collector_url="http://collector.example.net",
            node_id="node-a",
            region="Frankfurt",
            secret=SECRET,
        )


def test_collector_accepts_signed_agent_sample_and_persists_it(tmp_path):
    store = VantageStore(tmp_path / "vantages.sqlite3")
    handler = build_collector_handler({"node-a": SECRET}, store)
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        response = send_measurement(
            sample_payload(),
            collector_url=f"http://127.0.0.1:{server.server_port}",
            node_id="node-a",
            region="Frankfurt",
            secret=SECRET,
        )
        assert response["accepted"] is True
        assert response["node_id"] == "node-a"

        rows = store.list_samples(hours=24)
        assert len(rows) == 1
        assert rows[0]["node_id"] == "node-a"
        assert rows[0]["region"] == "Frankfurt"
        assert rows[0]["rtt_ms"] == 18.75
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_collector_rejects_replay_even_when_body_signature_is_valid(tmp_path):
    store = VantageStore(tmp_path / "vantages.sqlite3")
    handler = build_collector_handler({"node-a": SECRET}, store)
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        envelope = {
            "node_id": "node-a",
            "region": "Frankfurt",
            "sample": sample_payload(),
        }
        body = json.dumps(envelope, separators=(",", ":")).encode()
        headers = make_auth_headers(
            "node-a",
            SECRET,
            body,
            nonce="abcdef0123456789abcdef0123456789",
        )
        headers["Content-Type"] = "application/json"

        first = httpx.post(
            f"http://127.0.0.1:{server.server_port}/api/v1/samples",
            content=body,
            headers=headers,
        )
        second = httpx.post(
            f"http://127.0.0.1:{server.server_port}/api/v1/samples",
            content=body,
            headers=headers,
        )

        assert first.status_code == 201
        assert second.status_code == 401
        assert "replay" in second.text.lower()
        assert len(store.list_samples(hours=24)) == 1
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_agent_key_file_requires_strong_per_node_secrets(tmp_path):
    path = tmp_path / "agent-keys.json"
    path.write_text(json.dumps({"node-a": "too-short"}), encoding="utf-8")

    with pytest.raises(ValueError, match="32"):
        load_agent_keys(path)


def test_agent_key_file_loads_multiple_nodes(tmp_path):
    path = tmp_path / "agent-keys.json"
    path.write_text(
        json.dumps({"node-a": SECRET, "node-b": "b" * 64}),
        encoding="utf-8",
    )

    assert load_agent_keys(path) == {"node-a": SECRET, "node-b": "b" * 64}



def test_sqlite_nonce_replay_protection_survives_collector_restart(tmp_path):
    path = tmp_path / "vantages.sqlite3"
    first_instance = VantageStore(path)
    nonce = "fedcba9876543210fedcba9876543210"

    assert first_instance.consume_nonce("node-a", nonce, now=1_800_000_000)

    restarted_instance = VantageStore(path)
    assert restarted_instance.consume_nonce(
        "node-a",
        "0123456789abcdef0123456789abcdef",
        now=1_800_000_001,
    )
    assert not restarted_instance.consume_nonce(
        "node-a",
        nonce,
        now=1_800_000_002,
    )


def test_sqlite_retention_remains_bounded_after_reopening_store(tmp_path):
    path = tmp_path / "vantages.sqlite3"
    store = VantageStore(path, max_samples=3)
    now = datetime.now(timezone.utc).isoformat()

    for index in range(4):
        store.append_sample(
            {
                "node_id": "node-a",
                "region": "Frankfurt",
                "timestamp": now,
                "sequence": index,
                "target": "gateway",
                "host": "gateway.discord.gg",
                "transport": "icmp_echo",
                "status": "up",
                "rtt_ms": float(index + 1),
                "address": "203.0.113.5",
                "packet_loss_pct": 0.0,
            }
        )
    assert len(store.list_samples(hours=24)) == 3

    reopened = VantageStore(path, max_samples=3)
    reopened.append_sample(
        {
            "node_id": "node-a",
            "region": "Frankfurt",
            "timestamp": now,
            "sequence": 5,
            "target": "gateway",
            "host": "gateway.discord.gg",
            "transport": "icmp_echo",
            "status": "up",
            "rtt_ms": 5.0,
            "address": "203.0.113.5",
            "packet_loss_pct": 0.0,
        }
    )

    rows = reopened.list_samples(hours=24)
    assert len(rows) == 3
    assert {row["rtt_ms"] for row in rows} == {3.0, 4.0, 5.0}



def test_vantage_retention_cap_is_reconciled_when_configuration_changes(tmp_path):
    path = tmp_path / "vantages.sqlite3"
    initial = VantageStore(path, max_samples=5)
    timestamp = datetime.now(timezone.utc).isoformat()

    for index in range(5):
        initial.append_sample(
            {
                "node_id": "node-a",
                "region": "Frankfurt",
                "timestamp": timestamp,
                "sequence": index,
                "target": "gateway",
                "host": "gateway.discord.gg",
                "transport": "icmp_echo",
                "status": "up",
                "rtt_ms": float(index + 1),
                "address": "203.0.113.5",
                "packet_loss_pct": 0.0,
            }
        )

    reduced = VantageStore(path, max_samples=2)
    rows = reduced.list_samples(hours=24)

    assert len(rows) == 2
    assert {row["rtt_ms"] for row in rows} == {4.0, 5.0}



def test_upload_validation_rejects_unexpected_gateway_subdomains():
    from discord_api_trace.vantage import normalize_upload

    envelope = {
        "node_id": "node-a",
        "region": "Frankfurt",
        "sample": sample_payload(host="gateway.attacker.discord.gg"),
    }

    with pytest.raises(ValueError, match="host"):
        normalize_upload(envelope, authenticated_node_id="node-a")


def test_send_measurement_reuses_a_supplied_httpx_client():
    class FakeResponse:
        status_code = 201

        @staticmethod
        def json():
            return {"accepted": True, "id": 42, "node_id": "node-a"}

    class FakeClient:
        def __init__(self):
            self.calls = []

        def post(self, url, **kwargs):
            self.calls.append((url, kwargs))
            return FakeResponse()

    client = FakeClient()
    result = send_measurement(
        sample_payload(),
        collector_url="https://monitor.example.net",
        node_id="node-a",
        region="Frankfurt",
        secret=SECRET,
        client=client,
    )

    assert result["accepted"] is True
    assert len(client.calls) == 1
    assert client.calls[0][0] == "https://monitor.example.net/api/v1/samples"
    assert client.calls[0][1]["follow_redirects"] is False



@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("transport", ["icmp_echo"], "transport"),
        ("status", {"state": "up"}, "status"),
        ("requested_mode", ["auto"], "requested_mode"),
        ("rtt_ms", 10 ** 400, "RTT"),
        ("sample_packet_loss_pct", 10 ** 400, "packet loss"),
    ],
)
def test_upload_validation_rejects_malformed_types_and_numeric_overflow(field, value, message):
    from discord_api_trace.vantage import normalize_upload

    sample = sample_payload()
    sample[field] = value
    envelope = {
        "node_id": "node-a",
        "region": "Frankfurt",
        "sample": sample,
    }

    with pytest.raises(ValueError, match=message):
        normalize_upload(envelope, authenticated_node_id="node-a")



@pytest.mark.parametrize(
    ("framing_headers", "error"),
    [
        ("Content-Length: 2\r\nTransfer-Encoding: chunked\r\n", "transfer_encoding_not_supported"),
        ("Content-Length: 2\r\nContent-Length: 2\r\n", "duplicate_content_length"),
        ("Content-Length: 2\r\nContent-Type: text/plain\r\n", "duplicate_content_type"),
    ],
)
def test_collector_rejects_ambiguous_http_body_framing(tmp_path, framing_headers, error):
    import socket

    store = VantageStore(tmp_path / "vantages.sqlite3")
    handler = build_collector_handler({"node-a": SECRET}, store)
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        request = (
            f"POST /api/v1/samples HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{server.server_port}\r\n"
            "Content-Type: application/json\r\n"
            f"{framing_headers}"
            "Connection: close\r\n\r\n{}"
        ).encode("ascii")
        with socket.create_connection(("127.0.0.1", server.server_port), timeout=3) as client:
            client.sendall(request)
            response_parts = []
            while True:
                chunk = client.recv(4096)
                if not chunk:
                    break
                response_parts.append(chunk)
            response = b"".join(response_parts)

        assert b"400" in response.split(b"\r\n", 1)[0]
        assert error.encode("ascii") in response
        assert store.list_samples(hours=24) == []
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)



def test_read_only_vantage_store_does_not_change_configured_retention(tmp_path):
    path = tmp_path / "vantages.sqlite3"
    collector_store = VantageStore(path, max_samples=5)
    timestamp = datetime.now(timezone.utc).isoformat()

    for index in range(5):
        collector_store.append_sample(
            {
                "node_id": "node-a",
                "region": "Frankfurt",
                "timestamp": timestamp,
                "sequence": index,
                "target": "gateway",
                "host": "gateway.discord.gg",
                "transport": "icmp_echo",
                "status": "up",
                "rtt_ms": float(index + 1),
                "address": "203.0.113.5",
                "packet_loss_pct": 0.0,
            }
        )

    # A report process must not apply its own default cap to the DB.
    report_store = VantageStore(path, manage_retention=False)
    assert len(report_store.list_samples(hours=24)) == 5

    # A later collector open with its configured cap still owns retention.
    reopened_collector = VantageStore(path, max_samples=5)
    assert len(reopened_collector.list_samples(hours=24)) == 5



def test_authentication_rejects_duplicate_signature_headers():
    from email.message import Message

    now = 1_798_890_000.0
    body = b'{"value":1}'
    headers = Message()
    for name, value in make_auth_headers("node-a", SECRET, body, now=now).items():
        headers.add_header(name, value)
    headers.add_header("X-DAT-Node", "node-a")

    with pytest.raises(AuthenticationError, match="duplicate"):
        verify_auth(
            {"node-a": SECRET},
            headers,
            body,
            ReplayGuard(clock=lambda: now),
            now=now,
        )


def test_collector_server_sets_connection_timeout_before_header_parsing(monkeypatch):
    class FakeSocket:
        timeout = None

        def settimeout(self, value):
            self.timeout = value

    fake_socket = FakeSocket()
    monkeypatch.setattr(
        "http.server.ThreadingHTTPServer.get_request",
        lambda _server: (fake_socket, ("127.0.0.1", 12345)),
    )

    server = object.__new__(VantageHTTPServer)
    request, address = server.get_request()

    assert request is fake_socket
    assert address == ("127.0.0.1", 12345)
    assert fake_socket.timeout == 10.0



def test_report_only_vantage_store_rejects_mutations(tmp_path):
    store = VantageStore(tmp_path / "vantages.sqlite3", manage_retention=False)

    with pytest.raises(RuntimeError, match="report-only"):
        store.append_sample(
            {
                "node_id": "node-a",
                "region": "Frankfurt",
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "target": "gateway",
                "host": "gateway.discord.gg",
                "transport": "icmp_echo",
                "status": "up",
                "rtt_ms": 10.0,
            }
        )

    with pytest.raises(RuntimeError, match="report-only"):
        store.consume_nonce(
            "node-a",
            "0123456789abcdef0123456789abcdef",
            now=1_800_000_000,
        )



def test_agent_secret_rejects_unpaired_unicode_surrogates():
    from discord_api_trace.vantage import _validate_secret

    with pytest.raises(ValueError, match="UTF-8"):
        _validate_secret(chr(0xD800) * 64)


def test_region_label_rejects_unpaired_unicode_surrogates():
    from discord_api_trace.vantage import _validate_region

    with pytest.raises(ValueError, match="printable"):
        _validate_region("Frankfurt" + chr(0xD800))



def test_upload_validation_sanitizes_unprintable_fallback_diagnostics():
    from discord_api_trace.vantage import normalize_upload

    sample = sample_payload()
    sample["icmp_fallback_reason"] = "ICMP blocked" + chr(0xD800) + " by local policy"
    normalized = normalize_upload(
        {
            "node_id": "node-a",
            "region": "Frankfurt",
            "sample": sample,
        },
        authenticated_node_id="node-a",
    )

    assert normalized["fallback_reason"] == "ICMP blocked by local policy"



def test_hmac_signature_is_bound_to_the_agent_identity():
    now = 1_798_890_000.0
    body = b'{"value":1}'
    headers = make_auth_headers("node-a", SECRET, body, now=now)
    headers["X-DAT-Node"] = "node-b"

    with pytest.raises(AuthenticationError, match="signature"):
        verify_auth(
            {"node-a": SECRET, "node-b": SECRET},
            headers,
            body,
            ReplayGuard(clock=lambda: now),
            now=now,
        )


def test_collector_rejects_reused_agent_secrets(tmp_path):
    store = VantageStore(tmp_path / "vantages.sqlite3")

    with pytest.raises(ValueError, match="unique"):
        build_collector_handler(
            {"node-a": SECRET, "node-b": SECRET},
            store,
        )
