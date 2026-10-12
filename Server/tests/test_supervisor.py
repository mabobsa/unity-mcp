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
    instance = module.Supervisor("http://127.0.0.1:8080", tmp_path)
    monkeypatch.setattr(module, "check_health", Mock(return_value=False))
    monkeypatch.setattr(module, "port_is_open", Mock(return_value=False))
    instance.launch = Mock()
    return instance


def test_healthy_existing_server_is_preserved(monitor):
    module.check_health.return_value = True
    monitor.tick(0)
    monitor.launch.assert_not_called()


def test_consecutive_failures_required_before_restart(monitor):
    monitor.tick(0)
    monitor.tick(5)
    monitor.launch.assert_not_called()
    monitor.tick(10)
    monitor.launch.assert_called_once_with(10)


def test_unknown_process_on_port_is_never_killed(monitor):
    module.port_is_open.return_value = True
    for now in (0, 5, 10, 15):
        monitor.tick(now)
    monitor.launch.assert_not_called()


def test_startup_grace_keeps_owned_process_alive(monitor):
    child = Mock()
    child.poll.return_value = None
    monitor.child = child
    monitor.startup_deadline = 30
    for now in (0, 5, 10):
        monitor.tick(now)
    child.terminate.assert_not_called()
    monitor.tick(31)
    child.terminate.assert_called_once()


def test_manual_pause_stops_owned_child_and_suppresses_restart(monitor):
    child = Mock()
    child.poll.return_value = None
    monitor.child = child
    (monitor.state_dir / "paused").touch()
    for now in (0, 5, 10, 15):
        monitor.tick(now)
    child.terminate.assert_called_once()
    monitor.launch.assert_not_called()
    (monitor.state_dir / "paused").unlink()
    for now in (20, 25, 30):
        monitor.tick(now)
    monitor.launch.assert_called_once_with(30)


def test_restart_backoff_is_respected(monitor):
    monitor.next_launch = 20
    for now in (0, 5, 10, 15):
        monitor.tick(now)
    monitor.launch.assert_not_called()
    monitor.tick(20)
    monitor.launch.assert_called_once_with(20)


def test_healthy_period_resets_backoff(monitor):
    module.check_health.return_value = True
    monitor.restart_delay = 60
    monitor.tick(0)
    monitor.tick(59)
    assert monitor.restart_delay == 60
    monitor.tick(60)
    assert monitor.restart_delay == 1


def test_launch_redirects_stdin_and_owns_child(monkeypatch, tmp_path):
    child = Mock(pid=123)
    popen = Mock(return_value=child)
    monkeypatch.setattr(module.subprocess, "Popen", popen)
    instance = module.Supervisor("http://127.0.0.1:8080", tmp_path)
    instance.launch(10)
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
    instance.launch(10)
    try:
        assert popen.call_args.args[0][:4] == [str(runtime_python.resolve()), "-I", "-m", "main"]
    finally:
        child.poll.return_value = 0
        instance.stop_owned_child()


def test_missing_prepared_runtime_fails_without_fallback(tmp_path):
    with pytest.raises(ValueError, match="interpreter does not exist"):
        module.Supervisor("http://127.0.0.1:8080", tmp_path,
                          server_python=tmp_path / "missing.exe")
