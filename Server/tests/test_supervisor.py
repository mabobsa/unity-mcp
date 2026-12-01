from unittest.mock import Mock

import pytest

from cli import supervisor as module


@pytest.mark.parametrize("url", ["http://example.com:8080", "https://127.0.0.1:8080",
    "http://127.0.0.1", "http://u:p@127.0.0.1:8080", "http://127.0.0.1:8080/mcp"])
def test_rejects_non_loopback_or_ambiguous_endpoints(url):
    with pytest.raises(ValueError):
        module.parse_endpoint(url)


def test_singleton_lock_prevents_duplicate_watchdogs(tmp_path):
    lock = module.InstanceLock(tmp_path / "watchdog.lock")
    try:
        with pytest.raises(RuntimeError):
            module.InstanceLock(tmp_path / "watchdog.lock")
    finally:
        lock.close()
    second = module.InstanceLock(tmp_path / "watchdog.lock")
    second.close()


@pytest.fixture
def monitor(tmp_path, monkeypatch):
    instance = module.Supervisor("http://127.0.0.1:8765", tmp_path,
                                 unresponsive_grace=20, startup_timeout=10)
    monkeypatch.setattr(module, "time", Mock(wraps=module.time))
    module.time.monotonic.return_value = 0
    monkeypatch.setattr(module, "probe_health", Mock(return_value="timeout"))
    monkeypatch.setattr(module, "probe_port", Mock(return_value="connection-refused"))
    monkeypatch.setattr(module.subprocess, "Popen", Mock(
        side_effect=lambda *args, **kwargs: Mock(pid=123, poll=Mock(return_value=None))))
    instance.launch = Mock(wraps=instance.launch)
    yield instance
    instance.stop_owned_child()


def tick_at(monitor, *times):
    for now in times:
        module.time.monotonic.return_value = now
        monitor.tick()


def test_healthy_existing_server_is_preserved(monitor):
    module.probe_port.return_value = None
    module.probe_health.return_value = None
    tick_at(monitor, 0)
    monitor.launch.assert_not_called()


def test_closed_port_launches_on_first_tick(monitor):
    tick_at(monitor, 0)
    monitor.launch.assert_called_once_with(0, "connection-refused")
    module.probe_health.assert_not_called()


def test_unknown_process_on_port_is_never_killed(monitor, caplog):
    module.probe_port.return_value = None
    module.probe_health.return_value = "http-503"
    tick_at(monitor, 0, 20, 200)
    monitor.launch.assert_not_called()
    assert "leaving existing process intact failure=http-503" in caplog.text


def test_startup_grace_keeps_owned_process_alive_until_deadline(monitor):
    tick_at(monitor, 0)
    child = monitor.child
    tick_at(monitor, 1, 5, 9.99)
    child.terminate.assert_not_called()
    tick_at(monitor, 10)
    child.terminate.assert_called_once()
    assert monitor.launch.call_args.args == (10, "owned-port-closed")


def test_port_closing_after_listening_restarts_during_startup_grace(monitor, caplog):
    tick_at(monitor, 0)
    child = monitor.child
    module.probe_port.return_value = None
    tick_at(monitor, 1)
    module.probe_port.return_value = "connection-refused"
    tick_at(monitor, 2)
    child.terminate.assert_called_once()
    assert monitor.launch.call_args.args == (2, "owned-port-closed")
    assert "port=connection-refused unresponsive=1.0s startup_grace=10.0s listened=True" in caplog.text


def test_exited_child_relaunches_without_waiting_for_health_or_grace(monitor, caplog):
    tick_at(monitor, 0)
    child = monitor.child
    child.poll.return_value = 23
    monitor.unresponsive_multiplier = 4
    tick_at(monitor, 1)
    module.probe_health.assert_not_called()
    child.terminate.assert_not_called()
    assert monitor.child is not child
    assert monitor.launch.call_args.args == (1, "owned-process-exited")
    assert "exit_code=23; using launch backoff" in caplog.text


@pytest.mark.parametrize("port_result", [None, "timeout"])
def test_slow_health_within_grace_keeps_owned_child(monitor, port_result):
    tick_at(monitor, 0)
    child = monitor.child
    module.probe_port.return_value = port_result
    tick_at(monitor, 10, 11, 15, 29.99)
    module.probe_health.return_value = None
    tick_at(monitor, 30)
    child.terminate.assert_not_called()
    assert monitor.child is child
    assert monitor.unresponsive_since is None
    module.probe_health.assert_called_with(monitor.host, monitor.port, 10.0)


def test_unresponsive_restart_grace_escalates_caps_and_resets(monitor, caplog):
    tick_at(monitor, 0)
    before = 10
    for grace in (20, 40, 80, 80):
        child = monitor.child
        module.probe_port.return_value = None
        tick_at(monitor, before, before + grace - 0.01)
        child.terminate.assert_not_called()
        module.probe_port.side_effect = [None, "connection-refused"]
        tick_at(monitor, before + grace)
        module.probe_port.side_effect = None
        child.terminate.assert_called_once()
        assert monitor.launch.call_args.args == (before + grace, "owned-unresponsive")
        assert f"failure=timeout port=open unresponsive={grace}.0s grace={grace}.0s" in caplog.text
        before += grace + 10

    module.probe_health.return_value = None
    tick_at(monitor, before, before + 599)
    assert monitor.unresponsive_multiplier == 4
    tick_at(monitor, before + 600)
    assert monitor.unresponsive_multiplier == 1


def test_probe_duration_counts_towards_unresponsive_grace(monitor):
    tick_at(monitor, 0)
    child = monitor.child
    module.probe_port.return_value = None
    tick_at(monitor, 10)

    def time_out(*args):
        module.time.monotonic.return_value = 30
        return "timeout"

    module.probe_health.side_effect = time_out
    module.probe_port.side_effect = [None, "connection-refused"]
    tick_at(monitor, 20)
    child.terminate.assert_called_once()
    assert monitor.launch.call_args.args == (30, "owned-unresponsive")


def test_port_probe_does_not_confuse_partial_refusal_with_closed(monkeypatch):
    monkeypatch.setattr(module.socket, "getaddrinfo", Mock(return_value=[
        (module.socket.AF_INET6, module.socket.SOCK_STREAM, 6, "", ("::1", 8765, 0, 0)),
        (module.socket.AF_INET, module.socket.SOCK_STREAM, 6, "", ("127.0.0.1", 8765)),
    ]))
    connection = Mock()
    connection.connect.side_effect = [TimeoutError(), ConnectionRefusedError()]
    socket_context = Mock()
    socket_context.__enter__ = Mock(return_value=connection)
    socket_context.__exit__ = Mock(return_value=False)
    monkeypatch.setattr(module.socket, "socket", Mock(return_value=socket_context))
    assert module.probe_port("localhost", 8765) == "timeout"


@pytest.mark.parametrize("value", ["nan", "inf", "0", "-1"])
def test_invalid_cli_durations_are_rejected(value):
    with pytest.raises(SystemExit, match="2"):
        module.main(["--health-timeout", value])


def test_manual_pause_stops_owned_child_and_suppresses_restart(monitor):
    tick_at(monitor, 0)
    child = monitor.child
    monitor.launch.reset_mock()
    (monitor.state_dir / "paused").touch()
    tick_at(monitor, 5, 10, 15)
    child.terminate.assert_called_once()
    monitor.launch.assert_not_called()
    (monitor.state_dir / "paused").unlink()
    tick_at(monitor, 20)
    monitor.launch.assert_called_once_with(20, "connection-refused")


def test_restart_backoff_is_respected(monitor):
    monitor.next_launch = 20
    tick_at(monitor, 0, 5, 10, 15)
    monitor.launch.assert_not_called()
    tick_at(monitor, 20)
    monitor.launch.assert_called_once_with(20, "connection-refused")


def test_healthy_period_resets_backoff(monitor):
    module.probe_port.return_value = None
    module.probe_health.return_value = None
    monitor.restart_delay = 60
    tick_at(monitor, 0, 59)
    assert monitor.restart_delay == 60
    tick_at(monitor, 60)
    assert monitor.restart_delay == 1


def test_launch_redirects_stdin_and_owns_child(monkeypatch, tmp_path):
    child = Mock(pid=123)
    popen = Mock(return_value=child)
    monkeypatch.setattr(module.subprocess, "Popen", popen)
    instance = module.Supervisor("http://127.0.0.1:8080", tmp_path)
    instance.launch(10, "connection-refused")
    try:
        assert instance.child is child
        assert "--pidfile" in popen.call_args.args[0]
        assert popen.call_args.kwargs["stdin"] == module.subprocess.DEVNULL
        assert instance.restart_delay == 2
    finally:
        child.poll.return_value = 0
        instance.stop_owned_child()


def test_prepared_runtime_is_used_and_isolated_from_watchdog(monkeypatch, tmp_path):
    runtime_python = tmp_path / "prepared" / "python.exe"
    runtime_python.parent.mkdir()
    runtime_python.touch()
    child = Mock(pid=123)
    popen = Mock(return_value=child)
    monkeypatch.setattr(module.subprocess, "Popen", popen)
    instance = module.Supervisor("http://127.0.0.1:8080", tmp_path,
                                 server_python=runtime_python)
    instance.launch(10, "connection-refused")
    try:
        assert popen.call_args.args[0][:4] == [str(runtime_python.resolve()), "-I", "-m", "main"]
    finally:
        child.poll.return_value = 0
        instance.stop_owned_child()


def test_missing_prepared_runtime_fails_without_fallback(tmp_path):
    with pytest.raises(ValueError, match="interpreter does not exist"):
        module.Supervisor("http://127.0.0.1:8080", tmp_path,
                          server_python=tmp_path / "missing.exe")
