import argparse
import json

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
    assert "Watching Discord" in captured.err
    assert "watch stopped" in captured.err.lower()


@pytest.mark.parametrize(
    ("interval", "elapsed", "expected"),
    [(30, 4.5, 25.5), (30, 30, 0), (15, 20, 0), (60, 0, 60)],
)
def test_watch_cadence_uses_remaining_interval(interval, elapsed, expected):
    assert cli.watch_sleep_duration(interval, elapsed) == expected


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
