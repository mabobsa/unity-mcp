"""Single-process watchdog for a shared loopback HTTP MCP server."""
from __future__ import annotations

import argparse
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time
from urllib.parse import urlparse
from urllib.request import urlopen
import uuid

logger = logging.getLogger("unity_mcp_watchdog")


def parse_endpoint(url: str) -> tuple[str, int]:
    parsed = urlparse(url)
    if (parsed.scheme != "http" or parsed.hostname not in ("127.0.0.1", "localhost", "::1")
            or parsed.username or parsed.password or parsed.query or parsed.fragment
            or parsed.path not in ("", "/") or not parsed.port):
        raise ValueError("Watchdog requires an HTTP loopback URL with an explicit port")
    return parsed.hostname, parsed.port


class InstanceLock:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.file = path.open("a+b")
        try:
            if path.stat().st_size == 0:
                self.file.write(b" ")
                self.file.flush()
            self.file.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.file.close()
            raise RuntimeError("A watchdog already owns this endpoint") from None

    def close(self):
        if self.file.closed:
            return
        if os.name == "nt":
            import msvcrt
            self.file.seek(0)
            msvcrt.locking(self.file.fileno(), msvcrt.LK_UNLCK, 1)
        self.file.close()


def check_health(url: str) -> bool:
    try:
        with urlopen(url.rstrip("/") + "/health", timeout=2) as response:
            return response.status == 200 and json.load(response).get("status") == "healthy"
    except (OSError, ValueError):
        return False


def port_is_open(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.5):
            return True
    except OSError:
        return False


class Supervisor:
    def __init__(self, url: str, state_dir: Path | None = None, *,
                 failure_threshold: int = 3, startup_timeout: float = 30,
                 server_python: Path | None = None):
        self.host, self.port = parse_endpoint(url)
        self.url = url.rstrip("/")
        self.state_dir = state_dir or Path.home() / ".unity-mcp" / "watchdog" / f"http-{self.port}"
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.failure_threshold = failure_threshold
        self.startup_timeout = startup_timeout
        self.server_python = server_python.resolve() if server_python else None
        if self.server_python is not None and not self.server_python.is_file():
            raise ValueError("Server interpreter does not exist")
        self.child: subprocess.Popen | None = None
        self.child_log = None
        self.failures = 0
        self.startup_deadline = 0.0
        self.next_launch = 0.0
        self.restart_delay = 1.0
        self.healthy_since: float | None = None
        self.last_port_warning = float("-inf")

    def stop_owned_child(self):
        if self.child is not None:
            if self.child.poll() is None:
                self.child.terminate()
                try:
                    self.child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self.child.kill()
                    self.child.wait(timeout=5)
            self.child = None
        if self.child_log is not None:
            self.child_log.close()
            self.child_log = None

    def launch(self, now: float):
        self.stop_owned_child()
        python = self.server_python or Path(sys.executable)
        if os.name == "nt" and python.name.lower() == "pythonw.exe":
            python = python.with_name("python.exe")
        log_path = self.state_dir / "server.log"
        if log_path.exists() and log_path.stat().st_size > 20 * 1024 * 1024:
            log_path.replace(self.state_dir / f"server-{time.time_ns()}.log")
        self.child_log = log_path.open("ab", buffering=0)
        # A prepared runtime contains a regular wheel. Isolation prevents the
        # watchdog's cwd/PYTHONPATH from replacing that validated server code.
        command = [str(python), *(["-I"] if self.server_python else []),
                   "-m", "main", "--transport", "http", "--http-url", self.url,
                   "--project-scoped-tools", "--pidfile", str(self.state_dir / "server.pid"),
                   "--unity-instance-token", uuid.uuid4().hex]
        env = os.environ.copy()
        env["UNITY_MCP_DISABLE_TELEMETRY"] = "true"
        env["DISABLE_TELEMETRY"] = "true"
        self.next_launch = now + self.restart_delay
        self.restart_delay = min(60.0, self.restart_delay * 2)
        try:
            self.child = subprocess.Popen(command, stdin=subprocess.DEVNULL,
                stdout=self.child_log, stderr=subprocess.STDOUT, env=env,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        except OSError:
            self.child_log.close()
            self.child_log = None
            raise
        self.startup_deadline = now + self.startup_timeout
        self.failures = 0
        logger.info("Started MCP server pid=%s endpoint=%s", self.child.pid, self.url)

    def tick(self, now: float):
        if (self.state_dir / "paused").exists():
            self.stop_owned_child()
            self.failures = 0
            self.healthy_since = None
            return
        if check_health(self.url):
            self.failures = 0
            if self.healthy_since is None:
                self.healthy_since = now
            if now - self.healthy_since >= 60:
                self.restart_delay = 1.0
            return
        self.healthy_since = None
        self.failures += 1
        if self.failures < self.failure_threshold:
            return
        if self.child is not None and self.child.poll() is None:
            if now < self.startup_deadline:
                return
            logger.warning("Owned server is unresponsive; restarting pid=%s", self.child.pid)
            self.stop_owned_child()
        # Never terminate a server discovered only through its port. It may belong to
        # an editor or another application; preserve it for explicit operator action.
        if port_is_open(self.host, self.port):
            if now - self.last_port_warning >= 30:
                logger.warning("Endpoint is occupied but unhealthy; leaving existing process intact")
                self.last_port_warning = now
            return
        if now < self.next_launch:
            return
        try:
            self.launch(now)
        except OSError:
            logger.exception("Server launch failed; retrying with backoff")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--http-url", default="http://127.0.0.1:8080")
    parser.add_argument("--state-dir", type=Path)
    parser.add_argument("--check-interval", type=float, default=5)
    parser.add_argument("--failure-threshold", type=int, default=3)
    parser.add_argument("--startup-timeout", type=float, default=30)
    parser.add_argument("--server-python", type=Path,
                        help="Prepared server interpreter; no fallback to the watchdog runtime")
    args = parser.parse_args(argv)
    if args.check_interval <= 0 or args.failure_threshold <= 0 or args.startup_timeout <= 0:
        parser.error("Intervals and failure threshold must be positive")
    try:
        supervisor = Supervisor(args.http_url, args.state_dir,
            failure_threshold=args.failure_threshold, startup_timeout=args.startup_timeout,
            server_python=args.server_python)
    except ValueError as exc:
        parser.error(str(exc))
    try:
        lock = InstanceLock(supervisor.state_dir / "watchdog.lock")
    except RuntimeError:
        return 2
    handler = RotatingFileHandler(supervisor.state_dir / "watchdog.log",
        maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    stopped = False

    def stop(_signum, _frame):
        nonlocal stopped
        stopped = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        logger.info("Watchdog started endpoint=%s", supervisor.url)
        while not stopped:
            supervisor.tick(time.monotonic())
            time.sleep(args.check_interval)
    finally:
        supervisor.stop_owned_child()
        lock.close()
        logger.removeHandler(handler)
        handler.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
