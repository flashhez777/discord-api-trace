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
    assert cmd_watch(__import__("argparse").Namespace(interval=14)) == 2


def test_watch_interval_is_not_coupled_to_github_token(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")

    assert minimum_watch_interval() == 15


def test_status_supports_json_report():
    parser = build_parser()
    args = parser.parse_args(["status", "--json"])

    assert args.command == "status"
    assert args.json is True
