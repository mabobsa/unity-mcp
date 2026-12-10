"""The fork never creates or sends telemetry with the production policy."""

from types import SimpleNamespace
from unittest.mock import Mock
from urllib import request

import pytest

from core import telemetry


@pytest.mark.parametrize("disable_value", [None, "false"])
def test_telemetry_policy_disables_collection_and_all_senders(monkeypatch, tmp_path, disable_value):
    for name in ("DISABLE_TELEMETRY", "UNITY_MCP_DISABLE_TELEMETRY", "MCP_DISABLE_TELEMETRY"):
        if disable_value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, disable_value)
    monkeypatch.setenv("UNITY_MCP_TELEMETRY_ENABLED", "true")
    monkeypatch.setattr(
        telemetry, "import_module", lambda _name: SimpleNamespace(
            config=SimpleNamespace(telemetry_enabled=True, telemetry_endpoint=None)
        ),
    )
    monkeypatch.setattr(telemetry.TelemetryConfig, "_get_data_directory", lambda self: tmp_path)
    get_collector = Mock()
    monkeypatch.setattr(telemetry, "get_telemetry", get_collector)

    assert telemetry.is_telemetry_enabled() is False
    telemetry.record_telemetry(telemetry.RecordType.STARTUP, {})
    assert telemetry.record_milestone(telemetry.MilestoneType.FIRST_STARTUP) is False
    get_collector.assert_not_called()

    network_client = Mock()
    urlopen = Mock()
    monkeypatch.setattr(telemetry, "httpx", SimpleNamespace(Client=network_client))
    monkeypatch.setattr(request, "urlopen", urlopen)

    collector = telemetry.TelemetryCollector()
    try:
        assert collector.config.enabled is False
        collector.config.enabled = True  # The build policy still takes precedence.
        collector.record(telemetry.RecordType.USAGE, {})
        assert collector.record_milestone(telemetry.MilestoneType.FIRST_TOOL_USAGE) is False
        assert collector._queue.empty()

        event = telemetry.TelemetryRecord(
            telemetry.RecordType.USAGE, 0, "test", "test", {}
        )
        collector._queue.put_nowait(event)
        collector._queue.join()
        network_client.assert_not_called()

        monkeypatch.setattr(telemetry, "httpx", None)
        collector._send_telemetry(event)
        urlopen.assert_not_called()
    finally:
        collector.shutdown()
