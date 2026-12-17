import argparse
import json
import os

import pytest

import discord_api_trace.cli as cli
from discord_api_trace.cli import build_parser, cmd_watch, minimum_watch_interval


def test_cli_exposes_live_trace_and_json_watch_options():
    parser = build_parser()
    trace = parser.parse_args(["trace", "--json"])
    watch = parser.parse_args(["watch", "--interval", "20", "--json"])

    assert trace.command == "trace"
    assert trace.json is True
    assert watch.interval == 20
    assert watch.json is True


def test_traces_command_filters_probe_and_emits_json(tmp_path, capsys):
    state = {
        "telemetry_history": [
            {
                "timestamp": "2026-12-17T10:00:00+00:00",
                "probes": [
                    {
                        "id": "discord-api",
                        "spans": [
                            {
                                "trace_id": "a" * 32,
                                "span_id": "b" * 16,
                                "method": "GET",
                                "route": "/api/v10/gateway",
                                "http_status": 200,
                                "duration_ms": 12.5,
                                "attempt": 1,
                                "status": "ok",
                                "started_at": "2026-12-17T10:00:00.000+00:00",
                            }
                        ],
                    },
                    {
                        "id": "discord-web",
                        "spans": [
                            {
                                "trace_id": "c" * 32,
                                "span_id": "d" * 16,
                                "method": "GET",
                                "route": "/",
                                "http_status": 200,
                                "duration_ms": 7.5,
                                "attempt": 1,
                                "status": "ok",
                                "started_at": "2026-12-17T10:00:01.000+00:00",
                            }
                        ],
                    },
                ],
            }
        ]
    }
    cli.StateStore(tmp_path / "state.json").save(state)
    args = build_parser().parse_args(
        ["--data-dir", str(tmp_path), "traces", "--probe", "discord-api", "--json"]
    )

    assert cli.cmd_traces(args) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["count"] == 1
    assert result["traces"][0]["probe_id"] == "discord-api"
    assert result["traces"][0]["route"] == "/api/v10/gateway"


def test_watch_defaults_to_frequent_live_telemetry():
    parser = build_parser()
    args = parser.parse_args(["watch"])

    assert args.interval == 30
    assert minimum_watch_interval() == 15


def test_watch_enforces_safe_minimum_interval():
    assert cmd_watch(argparse.Namespace(interval=14)) == 2


def test_watch_interval_is_not_coupled_to_github_token(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    assert minimum_watch_interval() == 15


def test_status_supports_json_report():
    parser = build_parser()
    args = parser.parse_args(["status", "--json"])

    assert args.command == "status"
    assert args.json is True


def test_watch_json_writes_only_json_records_to_stdout(monkeypatch, capsys, tmp_path):
    sample = {
        "timestamp": "2026-12-10T00:00:00+00:00",
        "overall": "operational",
        "vantage": "local",
        "probes": [],
        "new_events": [],
    }
    monkeypatch.setattr(cli, "collect_telemetry", lambda *_args: sample)

    def stop_after_one(_seconds):
        raise KeyboardInterrupt

    monkeypatch.setattr(cli.time, "sleep", stop_after_one)
    args = argparse.Namespace(interval=15, json=True, data_dir=tmp_path)

    assert cmd_watch(args) == 0
    captured = capsys.readouterr()
    records = [line for line in captured.out.splitlines() if line.strip()]

    assert len(records) == 1
    assert json.loads(records[0]) == sample
    assert captured.err == ""
    assert "Watching Discord" not in captured.out


@pytest.mark.parametrize(
    ("interval", "elapsed", "expected"),
    [(30, 4.5, 25.5), (30, 30, 0), (15, 20, 0), (60, 0, 60)],
)
def test_watch_cadence_uses_remaining_interval(interval, elapsed, expected):
    assert cli.watch_sleep_duration(interval, elapsed) == expected



def test_watch_text_dashboard_has_no_startup_or_cadence_log_lines(monkeypatch, capsys, tmp_path):
    sample = {
        "timestamp": "2026-12-11T15:07:04+00:00",
        "overall": "operational",
        "vantage": "local",
        "probes": [],
        "status_page": None,
        "status_history": {},
        "errors": [],
        "new_events": [],
    }
    monkeypatch.setattr(cli, "collect_telemetry", lambda *_args: sample)
    monkeypatch.setattr(cli.time, "sleep", lambda _seconds: (_ for _ in ()).throw(KeyboardInterrupt()))
    args = argparse.Namespace(interval=15, json=False, data_dir=tmp_path)

    assert cmd_watch(args) == 0
    output = capsys.readouterr().out

    assert "DISCORD API TRACE" in output
    assert "Watching Discord live service telemetry" not in output
    assert "Next sample in" not in output
    assert "Sample duration:" not in output
    assert "INFO     discord_api_trace" not in output

def test_metrics_command_emits_prometheus_text(monkeypatch, capsys, tmp_path):
    import discord_api_trace.cli as cli

    state = {
        "telemetry_latest": {
            "overall": "operational",
            "timestamp": "2026-12-10T00:00:00+00:00",
            "probes": [],
            "status_page": {"status": {"indicator": "none"}, "components": []},
        },
        "telemetry_history": [],
    }
    monkeypatch.setattr(cli.StateStore, "load", lambda _self: state)
    args = argparse.Namespace(data_dir=tmp_path)

    assert cli.cmd_metrics(args) == 0
    output = capsys.readouterr().out
    assert output.startswith("# HELP discord_api_trace_info")
    assert "discord_api_trace_overall_status" in output


def test_cli_exposes_metrics_command():
    args = build_parser().parse_args(["metrics"])
    assert args.command == "metrics"


def test_doctor_json_reports_safe_runtime_proxy_dns_and_state_details(
    monkeypatch, capsys, tmp_path
):
    import discord_api_trace.cli as cli

    monkeypatch.setattr(cli, "resolve_host", lambda _host: (["203.0.113.8"], 1.25, None))
    monkeypatch.setattr(
        cli,
        "getproxies",
        lambda: {"https": "http://secret-user:secret-password@proxy.example:8080"},
    )
    monkeypatch.setattr(cli, "proxy_bypass", lambda host: host == "discord.com")
    args = argparse.Namespace(data_dir=tmp_path, json=True)

    assert cli.cmd_doctor(args) == 0
    output = capsys.readouterr().out
    report = json.loads(output)

    assert report["state"]["writable"] is True
    assert report["state"]["schema_version"] >= 4
    assert report["network"]["proxy_schemes_configured"] == ["https"]
    assert report["network"]["https_proxy_scheme"] == "http"
    assert report["network"]["proxy_guidance"] is None
    assert report["network"]["discord_proxy_bypass"] is True
    assert report["network"]["dns"]["addresses"] == ["203.0.113.8"]
    assert "secret-user" not in output
    assert "secret-password" not in output
    assert "proxy.example" not in output



def test_doctor_json_reports_safe_tls_trust_sources(monkeypatch, capsys, tmp_path):
    import discord_api_trace.cli as cli

    ca_file = tmp_path / "private-ca.pem"
    ca_file.write_text("test CA", encoding="ascii")
    monkeypatch.setenv("DISCORD_API_TRACE_CA_FILE", str(ca_file))
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.delenv("SSL_CERT_DIR", raising=False)
    monkeypatch.setattr(cli, "resolve_host", lambda _host: (["203.0.113.8"], 1.25, None))
    args = build_parser().parse_args(["doctor", "--json"])
    args.data_dir = tmp_path / "state"

    assert cli.cmd_doctor(args) == 0
    output = capsys.readouterr().out
    report = json.loads(output)

    assert report["tls"]["verification"] == "required"
    assert report["tls"]["system_trust_store"] is True
    assert report["tls"]["additional_ca_sources"]["DISCORD_API_TRACE_CA_FILE"] == {
        "configured": True,
        "available": True,
    }
    assert str(ca_file) not in output

def test_cli_exposes_doctor_json_command():
    args = build_parser().parse_args(["doctor", "--json"])
    assert args.command == "doctor"
    assert args.json is True


@pytest.mark.skipif(os.name == "nt", reason="Windows pathlib cannot construct a native POSIX Path; macOS CI checks the real default")
def test_macos_uses_application_support_for_default_state(monkeypatch):
    import discord_api_trace.cli as cli
    from pathlib import Path

    monkeypatch.setattr(cli.sys, "platform", "darwin")
    monkeypatch.delenv("DISCORD_API_TRACE_DATA", raising=False)
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    monkeypatch.setattr(Path, "home", lambda: Path("/Users/test-user"))

    assert cli.default_data_dir() == Path(
        "/Users/test-user/Library/Application Support/discord-api-trace"
    )


def test_ping_command_exposes_realtime_tcp_targets_and_sampling_options():
    args = build_parser().parse_args(
        ["ping", "--target", "gateway", "--interval", "0.5", "--count", "4", "--json"]
    )

    assert args.command == "ping"
    assert args.target == "gateway"
    assert args.interval == 0.5
    assert args.count == 4
    assert args.mode == "auto"
    assert args.json is True


def test_ping_json_emits_one_measured_record_per_sample(monkeypatch, capsys, tmp_path):
    samples = iter(
        [
            {
                "host": "gateway.discord.gg",
                "port": 443,
                "status": "up",
                "address": "203.0.113.5",
                "attempts": 1,
                "successes": 1,
                "packet_loss_pct": 0.0,
                "samples_ms": [21.5],
                "avg_ms": 21.5,
                "min_ms": 21.5,
                "max_ms": 21.5,
                "jitter_ms": 0.0,
                "errors": [],
            },
            {
                "host": "gateway.discord.gg",
                "port": 443,
                "status": "up",
                "address": "203.0.113.5",
                "attempts": 1,
                "successes": 1,
                "packet_loss_pct": 0.0,
                "samples_ms": [23.5],
                "avg_ms": 23.5,
                "min_ms": 23.5,
                "max_ms": 23.5,
                "jitter_ms": 0.0,
                "errors": [],
            },
        ]
    )
    monkeypatch.setattr(
        cli,
        "probe_icmp_echo",
        lambda *_args, **_kwargs: {
            "status": "down",
            "transport": "icmp_echo",
            "attempts": 1,
            "successes": 0,
            "packet_loss_pct": 100.0,
            "avg_ms": None,
            "errors": [{"error": "ICMP blocked"}],
            "error": "ICMP blocked",
        },
    )
    monkeypatch.setattr(cli, "probe_tcp_connect", lambda *_args, **_kwargs: next(samples))
    monkeypatch.setattr(cli, "resolve_host", lambda _host: (["203.0.113.5"], 0.5, None))
    monkeypatch.setattr(cli.time, "sleep", lambda _seconds: None)
    args = build_parser().parse_args(
        ["ping", "--target", "gateway", "--interval", "0.25", "--count", "2", "--json"]
    )
    args.data_dir = tmp_path

    assert cli.cmd_ping(args) == 0
    records = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.strip()]

    assert len(records) == 2
    assert records[0]["transport"] == "direct_tcp_connect"
    assert records[0]["requested_mode"] == "auto"
    assert records[0]["icmp_fallback_reason"] == "ICMP blocked"
    assert records[0]["icmp"]["packet_loss_pct"] == 100.0
    assert records[0]["host"] == "gateway.discord.gg"
    assert records[0]["rtt_ms"] == 21.5
    assert records[1]["sequence"] == 2
    assert records[1]["rolling"]["samples"] == 2
    assert records[1]["rolling"]["avg_ms"] == 22.5


def test_ping_cli_can_require_true_icmp_echo():
    args = build_parser().parse_args(["ping", "--mode", "icmp", "--target", "gateway"])

    assert args.mode == "icmp"
    assert args.target == "gateway"


def test_ping_auto_mode_uses_icmp_reply_without_tcp_fallback(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(cli, "resolve_host", lambda _host: (["203.0.113.5"], 0.2, None))
    monkeypatch.setattr(
        cli,
        "probe_icmp_echo",
        lambda *_args, **_kwargs: {
            "status": "up",
            "transport": "icmp_echo",
            "address": "203.0.113.5",
            "attempts": 1,
            "successes": 1,
            "packet_loss_pct": 0.0,
            "samples_ms": [13.0],
            "avg_ms": 13.0,
            "min_ms": 13.0,
            "max_ms": 13.0,
            "jitter_ms": 0.0,
            "errors": [],
            "error": None,
        },
    )
    monkeypatch.setattr(
        cli,
        "probe_tcp_connect",
        lambda *_args, **_kwargs: pytest.fail("TCP fallback must not run after an ICMP reply"),
    )
    args = build_parser().parse_args(
        ["ping", "--target", "gateway", "--count", "1", "--json"]
    )
    args.data_dir = tmp_path

    assert cli.cmd_ping(args) == 0
    record = json.loads(capsys.readouterr().out.strip())

    assert record["transport"] == "icmp_echo"
    assert record["rtt_ms"] == 13.0
    assert record["icmp"] is None



def test_rolling_ping_jitter_does_not_bridge_failed_samples():
    from collections import deque

    result = cli._rolling_ping_stats(deque([10.0, None, 40.0, 42.0], maxlen=60))

    assert result["samples"] == 4
    assert result["successes"] == 3
    assert result["failures"] == 1
    assert result["packet_loss_pct"] == 25.0
    # Only the adjacent successful pair contributes; the 30 ms jump spans loss.
    assert result["jitter_ms"] == 2.0


def test_cli_exposes_agent_collector_and_vantages_commands():
    parser = build_parser()
    agent = parser.parse_args([
        "agent",
        "--collector-url",
        "https://monitor.example.net",
        "--node-id",
        "eu-frankfurt-1",
        "--region",
        "Frankfurt",
        "--target",
        "all",
        "--count",
        "3",
    ])
    collect = parser.parse_args([
        "collect",
        "--key-file",
        "agent-keys.json",
        "--port",
        "8787",
    ])
    vantages = parser.parse_args(["vantages", "--hours", "6", "--json"])

    assert agent.command == "agent"
    assert agent.collector_url == "https://monitor.example.net"
    assert agent.node_id == "eu-frankfurt-1"
    assert agent.region == "Frankfurt"
    assert agent.target == "all"
    assert agent.count == 3
    assert collect.command == "collect"
    assert collect.key_file.name == "agent-keys.json"
    assert collect.port == 8787
    assert vantages.command == "vantages"
    assert vantages.hours == 6
    assert vantages.json is True



def test_cli_exposes_github_app_device_authentication():
    args = build_parser().parse_args(["auth", "--client-id", "Iv23exampleClientId"])

    assert args.command == "auth"
    assert args.client_id == "Iv23exampleClientId"



def test_cmd_auth_requires_client_id_without_network(monkeypatch, capsys):
    monkeypatch.delenv("DISCORD_API_TRACE_GITHUB_CLIENT_ID", raising=False)
    args = build_parser().parse_args(["auth"])

    assert cli.cmd_auth(args) == 2
    assert "DISCORD_API_TRACE_GITHUB_CLIENT_ID" in capsys.readouterr().err
def test_doctor_explains_https_proxy_listener_mismatch_without_leaking_credentials(
    monkeypatch, capsys, tmp_path
):
    monkeypatch.setattr(cli, "resolve_host", lambda _host: (["203.0.113.8"], 1.25, None))
    monkeypatch.setattr(
        cli,
        "getproxies",
        lambda: {"https": "https://private-name:private-secret@proxy.example:443"},
    )
    monkeypatch.setattr(cli, "proxy_bypass", lambda _host: False)
    args = build_parser().parse_args(["doctor", "--json"])
    args.data_dir = tmp_path

    assert cli.cmd_doctor(args) == 0
    output = capsys.readouterr().out
    report = json.loads(output)

    assert report["network"]["https_proxy_scheme"] == "https"
    assert "HTTP CONNECT" in report["network"]["proxy_guidance"]
    assert "http://" in report["network"]["proxy_guidance"]
    assert "private-name" not in output
    assert "private-secret" not in output
    assert "proxy.example" not in output


def test_discord_ico_is_bundled_as_a_valid_windows_icon():
    from pathlib import Path

    icon = Path(cli.__file__).resolve().parent / "assets" / "discord.ico"
    data = icon.read_bytes()

    assert data[:4] == bytes((0, 0, 1, 0))
    assert data[4] >= 1


def test_netdiag_parser_exposes_protocol_controls():
    args = build_parser().parse_args([
        "netdiag", "--host", "gateway.discord.gg", "--samples", "5",
        "--no-stun", "--no-icmp", "--no-http3", "--no-doq", "--json",
    ])

    assert args.command == "netdiag"
    assert args.host == "gateway.discord.gg"
    assert args.samples == 5
    assert args.no_stun is True
    assert args.no_icmp is True
    assert args.no_http3 is True
    assert args.no_doq is True
    assert args.json is True


def test_netdiag_json_emits_complete_report(monkeypatch, capsys):
    report = {
        "host": "discord.com",
        "summary": {"up": 1, "degraded": 0, "down": 0, "unavailable": 0},
        "probes": [{"name": "DNS", "protocol": "DNS/UDP", "status": "up", "rtt_ms": 4.2}],
    }
    observed = {}

    def fake_run(host, **kwargs):
        observed["host"] = host
        observed.update(kwargs)
        return report

    monkeypatch.setattr(cli, "run_network_diagnostics", fake_run)
    args = build_parser().parse_args(["netdiag", "--json"])

    assert cli.cmd_netdiag(args) == 0
    assert json.loads(capsys.readouterr().out) == report
    assert observed["host"] == "discord.com"
    assert observed["include_udp"] is True
    assert observed["include_icmp"] is True
    assert observed["include_http3"] is True
    assert observed["include_doq"] is True



def test_windows_icon_messages_use_pointer_sized_lparam_without_truncation():
    from discord_api_trace.cli import _send_windows_icon_messages

    class FakeSendMessage:
        def __init__(self):
            self.calls = []
            self.argtypes = None
            self.restype = None

        def __call__(self, *args):
            self.calls.append(args)
            return 0

    class FakeUser32:
        def __init__(self):
            self.SendMessageW = FakeSendMessage()

    user32 = FakeUser32()
    window = 0x12345678
    icon_handle = 0x1234567887654321

    _send_windows_icon_messages(user32, window, icon_handle)

    send_message = user32.SendMessageW
    assert send_message.argtypes[-1] == cli.ctypes.c_ssize_t
    pointer_mask = (1 << (cli.ctypes.sizeof(cli.ctypes.c_void_p) * 8)) - 1
    assert send_message.calls[0][3].value & pointer_mask == icon_handle
    assert send_message.calls[1][3].value & pointer_mask == icon_handle
    assert send_message.calls[0][2].value == 0
    assert send_message.calls[1][2].value == 1
