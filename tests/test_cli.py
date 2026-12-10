from argparse import Namespace

from discord_api_trace.cli import build_parser, cmd_watch, minimum_watch_interval


def test_cli_exposes_monitoring_and_logging_options():
    parser = build_parser()
    args = parser.parse_args(["--log-level", "DEBUG", "--json-logs", "scan", "--json"])

    assert args.log_level == "DEBUG"
    assert args.json_logs is True
    assert args.json is True


def test_unauthenticated_watch_interval_is_at_least_five_minutes(monkeypatch):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)

    assert minimum_watch_interval() == 300
    assert cmd_watch(Namespace(interval=299)) == 2


def test_authenticated_watch_can_poll_once_per_minute(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")

    assert minimum_watch_interval() == 60
    assert cmd_watch(Namespace(interval=59)) == 2
