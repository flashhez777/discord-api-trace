from discord_api_trace.network import probe_tcp_connect


class FakeSocket:
    def __init__(self, address):
        self.address = address
        self.closed = False

    def getpeername(self):
        return (self.address, 443)

    def close(self):
        self.closed = True


def test_tcp_probe_measures_real_connection_attempts_and_reports_summary():
    calls = []

    def connector(address, *, timeout):
        calls.append((address, timeout))
        return FakeSocket(address[0])

    result = probe_tcp_connect(
        "gateway.discord.gg",
        addresses=["203.0.113.5", "2001:db8::5"],
        samples=3,
        timeout=1.25,
        connector=connector,
    )

    assert result["status"] == "up"
    assert result["transport"] == "direct_tcp_connect"
    assert result["host"] == "gateway.discord.gg"
    assert result["port"] == 443
    assert result["address"] == "203.0.113.5"
    assert result["attempts"] == 3
    assert result["successes"] == 3
    assert result["packet_loss_pct"] == 0
    assert len(result["samples_ms"]) == 3
    assert result["min_ms"] <= result["avg_ms"] <= result["max_ms"]
    assert result["jitter_ms"] is not None
    assert len(calls) == 3
    assert all(timeout == 1.25 for _address, timeout in calls)


def test_tcp_probe_counts_failed_handshakes_as_packet_loss():
    calls = {"count": 0}

    def connector(address, *, timeout):
        calls["count"] += 1
        if calls["count"] == 2:
            raise OSError("connection refused")
        return FakeSocket(address[0])

    result = probe_tcp_connect(
        "discord.com",
        addresses=["203.0.113.8"],
        samples=3,
        connector=connector,
    )

    assert result["status"] == "up"
    assert result["attempts"] == 3
    assert result["successes"] == 2
    assert result["packet_loss_pct"] == 33.33
    assert len(result["samples_ms"]) == 2
    assert result["errors"][0]["sample"] == 2
    assert "connection refused" in result["errors"][0]["error"]


def test_tcp_probe_does_not_invent_rtt_when_dns_has_no_addresses():
    result = probe_tcp_connect("unresolved.discord.gg", addresses=[])

    assert result["status"] == "unknown"
    assert result["attempts"] == 0
    assert result["samples_ms"] == []
    assert result["avg_ms"] is None
    assert result["packet_loss_pct"] is None


def test_tcp_probe_falls_back_to_another_resolved_address():
    attempted = []

    def connector(address, *, timeout):
        attempted.append(address[0])
        if address[0] == "2001:db8::5":
            raise OSError("IPv6 path unavailable")
        return FakeSocket(address[0])

    result = probe_tcp_connect(
        "gateway.discord.gg",
        addresses=["2001:db8::5", "203.0.113.5"],
        samples=2,
        connector=connector,
    )

    assert result["status"] == "up"
    assert result["address"] == "203.0.113.5"
    assert result["attempts"] == 2
    assert result["successes"] == 2
    assert result["packet_loss_pct"] == 0
    assert attempted == [
        "2001:db8::5", "203.0.113.5",
        "2001:db8::5", "203.0.113.5",
    ]
    assert len(result["fallback_errors"]) == 2
    assert result["errors"] == []


def test_icmp_probe_reports_actual_echo_rtt_samples():
    values = iter([12.5, 14.0, 13.0])

    result = __import__(
        "discord_api_trace.network", fromlist=["probe_icmp_echo"]
    ).probe_icmp_echo(
        "gateway.discord.gg",
        addresses=["203.0.113.5", "2001:db8::5"],
        samples=3,
        timeout=1.0,
        sender=lambda address, timeout: next(values),
    )

    assert result["status"] == "up"
    assert result["transport"] == "icmp_echo"
    assert result["host"] == "gateway.discord.gg"
    assert result["address"] == "203.0.113.5"
    assert result["attempts"] == 3
    assert result["successes"] == 3
    assert result["packet_loss_pct"] == 0
    assert result["samples_ms"] == [12.5, 14.0, 13.0]
    assert result["avg_ms"] == 13.17


def test_icmp_probe_counts_echo_timeouts_as_packet_loss():
    from discord_api_trace.network import probe_icmp_echo

    def timeout(_address, _timeout):
        raise TimeoutError("ICMP echo timeout")

    result = probe_icmp_echo(
        "discord.com",
        addresses=["203.0.113.8"],
        samples=2,
        sender=timeout,
    )

    assert result["status"] == "down"
    assert result["transport"] == "icmp_echo"
    assert result["attempts"] == 2
    assert result["successes"] == 0
    assert result["packet_loss_pct"] == 100
    assert result["avg_ms"] is None
    assert "ICMP echo timeout" in result["errors"][0]["error"]


def test_icmp_probe_reports_unsupported_when_only_ipv6_is_resolved():
    from discord_api_trace.network import probe_icmp_echo

    result = probe_icmp_echo(
        "gateway.discord.gg",
        addresses=["2001:db8::5"],
        sender=lambda *_args: 10.0,
    )

    assert result["status"] == "unknown"
    assert result["transport"] == "icmp_echo"
    assert result["attempts"] == 0
    assert result["avg_ms"] is None
    assert "IPv4" in result["error"]
