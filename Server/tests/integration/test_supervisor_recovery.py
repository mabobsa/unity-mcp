"""Exercise recovery against an isolated real HTTP server, never the shared port."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import threading
import time
from unittest.mock import Mock
from urllib.request import urlopen

import pytest
from websockets.sync.client import connect

from cli.supervisor import Supervisor, check_health


def wait_for(predicate, timeout=45):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.2)
    raise AssertionError("Isolated watchdog/server did not reach the expected state")


def verify_plugin_registration(url):
    # Simulated plugins keep this test independent of all open Unity editors.
    with connect(url.replace("http://", "ws://") + "/hub/plugin", open_timeout=5) as plugin:
        assert json.loads(plugin.recv(timeout=5))["type"] == "welcome"
        plugin.send(json.dumps({"type": "register", "project_hash": "isolated-runtime-probe",
                                "project_name": "IsolatedRuntimeProbe", "unity_version": "6000.3.12f1"}))
        registered = json.loads(plugin.recv(timeout=5))
        assert registered["type"] == "registered"

        def listed():
            with urlopen(url + "/api/instances", timeout=5) as response:
                return "isolated-runtime-probe" in response.read().decode("utf-8")

        wait_for(listed, timeout=10)

        # integration/conftest.py stubs FastMCP; use a clean process for the
        # actual HTTP MCP handshake rather than inheriting those test doubles.
        probe = subprocess.run([sys.executable, "-I",
            str(Path(__file__).with_name("supervisor_mcp_probe.py")), url],
            capture_output=True, text=True, timeout=20,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        assert probe.returncode == 0, probe.stdout + probe.stderr


def test_real_health_timeout_within_grace_preserves_owned_child(tmp_path):
    allow_response = threading.Event()
    received_request = threading.Event()

    class HealthHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            if not allow_response.is_set():
                received_request.set()
                allow_response.wait(timeout=5)
                return
            body = b'{"status":"healthy"}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), HealthHandler) as server:
        port = server.server_port
        assert port != 8080
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            monitor = Supervisor(f"http://127.0.0.1:{port}", tmp_path,
                                 health_timeout=0.5, unresponsive_grace=60)
            child = Mock(pid=123, poll=Mock(return_value=None))
            monitor.child = child
            monitor.tick()
            assert received_request.is_set()
            assert monitor.unresponsive_since is not None
            allow_response.set()
            monitor.health_timeout = 2
            monitor.tick()
            assert monitor.child is child
            child.terminate.assert_not_called()
            assert monitor.unresponsive_since is None
        finally:
            allow_response.set()
            server.shutdown()
            worker.join(timeout=5)


@pytest.mark.parametrize("runtime", ["default", "prepared"])
def test_real_server_recovers_and_honors_pause(tmp_path, runtime):
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    assert port != 8080
    url = f"http://127.0.0.1:{port}"
    command = [sys.executable, "-m", "cli.supervisor", "--http-url", url,
        "--state-dir", str(tmp_path), "--check-interval", "0.2",
        "--health-timeout", "2", "--unresponsive-grace", "120"]
    if runtime == "prepared":
        runtime_python = os.environ.get("MCP_TEST_SERVER_PYTHON")
        if not runtime_python:
            pytest.skip("Set MCP_TEST_SERVER_PYTHON to verify a prepared server runtime")
        assert Path(runtime_python).is_file()
        command.extend(["--server-python", runtime_python])
    watchdog = subprocess.Popen(command, cwd=Path(__file__).resolve().parents[2],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)

    def ready_pid():
        pidfile = tmp_path / "server.pid"
        if watchdog.poll() is not None:
            raise AssertionError("Isolated watchdog exited")
        if not pidfile.exists() or not check_health(url, timeout=1):
            return None
        return int(pidfile.read_text())

    try:
        first_pid = wait_for(ready_pid)
        verify_plugin_registration(url)
        duplicate = subprocess.run(command, cwd=Path(__file__).resolve().parents[2],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=15,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        assert duplicate.returncode == 2
        os.kill(first_pid, signal.SIGTERM)
        second_pid = wait_for(lambda: (pid if (pid := ready_pid()) != first_pid else None))
        verify_plugin_registration(url)
        (tmp_path / "paused").touch()
        wait_for(lambda: not check_health(url, timeout=1))
        time.sleep(1)
        assert not check_health(url, timeout=1)
        (tmp_path / "paused").unlink()
        third_pid = wait_for(lambda: (pid if (pid := ready_pid()) != second_pid else None))
        assert third_pid != first_pid
        verify_plugin_registration(url)
    finally:
        # Let the watchdog clean up its own child before terminating it.
        (tmp_path / "paused").touch()
        try:
            wait_for(lambda: not check_health(url, timeout=1), timeout=10)
        finally:
            watchdog.terminate()
            watchdog.wait(timeout=10)
