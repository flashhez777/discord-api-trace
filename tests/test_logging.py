import json
import logging

from discord_api_trace.logging_config import configure_logging


def test_configure_logging_writes_json_log_records(tmp_path):
    log_file = tmp_path / "logs" / "monitor.log"
    configure_logging(level="INFO", log_file=log_file, json_logs=True)
    logging.getLogger("discord_api_trace.test").info("monitor started")

    for handler in logging.getLogger().handlers:
        handler.flush()

    records = [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines()]
    assert records[-1]["level"] == "INFO"
    assert records[-1]["message"] == "monitor started"
    assert records[-1]["logger"] == "discord_api_trace.test"
