"""Exercise recovery against an isolated real HTTP server, never the shared port."""
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time

from cli.supervisor import check_health


def wait_for(predicate, timeout=45):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.2)
    raise AssertionError("Isolated watchdog/server did not reach the expected state")


def test_real_server_recovers_and_honors_pause(tmp_path):
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    assert port != 8080
    url = f"http://127.0.0.1:{port}"
    command = [sys.executable, "-m", "cli.supervisor", "--http-url", url,
        "--state-dir", str(tmp_path), "--check-interval", "0.2", "--failure-threshold", "2"]
    watchdog = subprocess.Popen(command, cwd=Path(__file__).resolve().parents[2],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)

    def ready_pid():
        pidfile = tmp_path / "server.pid"
        if watchdog.poll() is not None:
            raise AssertionError("Isolated watchdog exited")
        if not pidfile.exists() or not check_health(url):
            return None
        return int(pidfile.read_text())

    try:
        first_pid = wait_for(ready_pid)
        duplicate = subprocess.run(command, cwd=Path(__file__).resolve().parents[2],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=15,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        assert duplicate.returncode == 2
        os.kill(first_pid, signal.SIGTERM)
        second_pid = wait_for(lambda: (pid if (pid := ready_pid()) != first_pid else None))
        (tmp_path / "paused").touch()
        wait_for(lambda: not check_health(url))
        time.sleep(1)
        assert not check_health(url)
        (tmp_path / "paused").unlink()
        third_pid = wait_for(lambda: (pid if (pid := ready_pid()) != second_pid else None))
        assert third_pid != first_pid
    finally:
        # Let the watchdog clean up its own child before terminating it.
        (tmp_path / "paused").touch()
        try:
            wait_for(lambda: not check_health(url), timeout=10)
        finally:
            watchdog.terminate()
            watchdog.wait(timeout=10)
