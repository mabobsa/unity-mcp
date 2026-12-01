"""Single-process watchdog for a shared loopback HTTP MCP server."""
from __future__ import annotations

import argparse
from http.client import HTTPConnection, HTTPException
import json
import logging
from logging.handlers import RotatingFileHandler
import math
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time
from urllib.parse import urlparse
import uuid

logger = logging.getLogger("unity_mcp_watchdog")

DEFAULT_HEALTH_TIMEOUT = 10.0
DEFAULT_UNRESPONSIVE_GRACE = 240.0
DEFAULT_STARTUP_TIMEOUT = 120.0
TCP_PROBE_TIMEOUT = 3.0
MAX_UNRESPONSIVE_MULTIPLIER = 4
UNRESPONSIVE_RESET_AFTER = 600.0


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


def connection_failure(error: OSError) -> str:
    if isinstance(error, ConnectionRefusedError):
        return "connection-refused"
    if isinstance(error, TimeoutError):
        return "timeout"
    return "connection-error"


def probe_health(host: str, port: int, timeout: float) -> str | None:
    connection = HTTPConnection(host, port, timeout=timeout)
    try:
        connection.request("GET", "/health")
        with connection.getresponse() as response:
            if response.status != 200:
                return f"http-{response.status}"
            body = json.loads(response.read())
            if isinstance(body, dict) and body.get("status") == "healthy":
                return None
            return "invalid-response"
    except OSError as error:
        return connection_failure(error)
    except (HTTPException, ValueError):
        return "invalid-response"
    finally:
        connection.close()


def check_health(url: str, timeout: float = DEFAULT_HEALTH_TIMEOUT) -> bool:
    host, port = parse_endpoint(url)
    return probe_health(host, port, timeout) is None


def probe_port(host: str, port: int) -> str | None:
    # With localhost, one address family may refuse while the other times out.
    # Treat the port as closed only if every address explicitly refuses.
    # On Windows, loopback refusal can take more than two seconds to arrive.
    try:
        addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        return "connection-error"
    if not addresses:
        return "connection-error"
    failure = "connection-refused"
    for family, kind, protocol, _, address in addresses:
        try:
            with socket.socket(family, kind, protocol) as connection:
                connection.settimeout(TCP_PROBE_TIMEOUT)
                connection.connect(address)
                return None
        except OSError as error:
            result = connection_failure(error)
            if result != "connection-refused":
                failure = result
    return failure


class Supervisor:
    def __init__(self, url: str, state_dir: Path | None = None, *,
                 health_timeout: float = DEFAULT_HEALTH_TIMEOUT,
                 unresponsive_grace: float = DEFAULT_UNRESPONSIVE_GRACE,
                 startup_timeout: float = DEFAULT_STARTUP_TIMEOUT,
                 server_python: Path | None = None):
        self.host, self.port = parse_endpoint(url)
        self.url = url.rstrip("/")
        self.state_dir = state_dir or Path.home() / ".unity-mcp" / "watchdog" / f"http-{self.port}"
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.health_timeout = health_timeout
        self.unresponsive_grace = unresponsive_grace
        self.startup_timeout = startup_timeout
        self.server_python = server_python.resolve() if server_python else None
        if self.server_python is not None and not self.server_python.is_file():
            raise ValueError("Server interpreter does not exist")
        self.child: subprocess.Popen | None = None
        self.child_log = None
        self.startup_deadline = 0.0
        self.child_has_listened = False
        self.next_launch = 0.0
        self.restart_delay = 1.0
        self.healthy_since: float | None = None
        self.unresponsive_since: float | None = None
        self.unresponsive_multiplier = 1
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

    def launch(self, now: float, reason: str):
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
        self.child_has_listened = False
        self.unresponsive_since = None
        self.healthy_since = None
        logger.info("Started MCP server pid=%s endpoint=%s reason=%s startup_grace=%.1fs",
                    self.child.pid, self.url, reason, self.startup_timeout)

    def observe_healthy(self, now: float):
        self.unresponsive_since = None
        if self.healthy_since is None:
            self.healthy_since = now
        healthy_duration = now - self.healthy_since
        if healthy_duration >= 60:
            self.restart_delay = 1.0
        if healthy_duration >= UNRESPONSIVE_RESET_AFTER:
            self.unresponsive_multiplier = 1

    def reap_exited_child(self) -> bool:
        if self.child is None or (exit_code := self.child.poll()) is None:
            return False
        logger.warning("Owned server exited pid=%s exit_code=%s; using launch backoff",
                       self.child.pid, exit_code)
        self.stop_owned_child()
        self.healthy_since = None
        self.unresponsive_since = None
        return True

    def ensure_server(self, reason: str | None = None):
        # Never terminate a server discovered only through its port. It may belong to
        # an editor or another application; preserve it for explicit operator action.
        port_failure = probe_port(self.host, self.port)
        if port_failure != "connection-refused":
            failure = port_failure or probe_health(self.host, self.port, self.health_timeout)
            now = time.monotonic()
            if failure is None:
                self.observe_healthy(now)
                return
            self.healthy_since = None
            if now - self.last_port_warning >= 30:
                logger.warning("Endpoint may be occupied; leaving existing process intact failure=%s",
                               failure)
                self.last_port_warning = now
            return
        self.healthy_since = None
        now = time.monotonic()
        if now < self.next_launch or (self.state_dir / "paused").exists():
            return
        try:
            self.launch(now, reason or port_failure)
        except OSError:
            logger.exception("Server launch failed; retrying with backoff reason=%s",
                             reason or port_failure)

    def tick(self):
        if (self.state_dir / "paused").exists():
            self.stop_owned_child()
            self.unresponsive_since = None
            self.healthy_since = None
            return
        if self.child is None:
            self.ensure_server()
            return
        if self.reap_exited_child():
            self.ensure_server("owned-process-exited")
            return

        probe_started = time.monotonic()
        failure = probe_health(self.host, self.port, self.health_timeout)
        if failure is None:
            self.child_has_listened = True
            self.observe_healthy(time.monotonic())
            return

        self.healthy_since = None
        port_failure = probe_port(self.host, self.port)
        if self.reap_exited_child():
            self.ensure_server("owned-process-exited")
            return
        now = time.monotonic()
        if port_failure is None:
            self.child_has_listened = True
        if port_failure == "connection-refused":
            duration = now - (self.unresponsive_since if self.unresponsive_since is not None
                              else probe_started)
            self.unresponsive_since = None
            if not self.child_has_listened and now < self.startup_deadline:
                return
            logger.warning("Owned server port closed; restarting pid=%s failure=%s port=%s "
                           "unresponsive=%.1fs startup_grace=%.1fs listened=%s",
                           self.child.pid, failure, port_failure, duration,
                           self.startup_timeout, self.child_has_listened)
            self.stop_owned_child()
            self.ensure_server("owned-port-closed")
            return

        if self.unresponsive_since is None:
            self.unresponsive_since = probe_started
        duration = now - self.unresponsive_since
        grace = self.unresponsive_grace * self.unresponsive_multiplier
        if now < self.startup_deadline or duration < grace:
            return
        logger.warning("Owned server is unresponsive; restarting pid=%s failure=%s port=%s "
                       "unresponsive=%.1fs grace=%.1fs health_timeout=%.1fs", self.child.pid,
                       failure, port_failure or "open", duration, grace, self.health_timeout)
        self.unresponsive_multiplier = min(MAX_UNRESPONSIVE_MULTIPLIER, self.unresponsive_multiplier * 2)
        self.stop_owned_child()
        self.ensure_server("owned-unresponsive")


def positive_seconds(value: str) -> float:
    seconds = float(value)
    if not math.isfinite(seconds) or seconds <= 0:
        raise argparse.ArgumentTypeError("Duration must be finite and positive")
    return seconds


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--http-url", default="http://127.0.0.1:8080")
    parser.add_argument("--state-dir", type=Path)
    parser.add_argument("--check-interval", type=positive_seconds, default=5.0)
    parser.add_argument("--health-timeout", type=positive_seconds, default=DEFAULT_HEALTH_TIMEOUT,
                        help="Health probe socket timeout in seconds (default: %(default)s)")
    parser.add_argument("--unresponsive-grace", type=positive_seconds, default=DEFAULT_UNRESPONSIVE_GRACE,
                        help="Initial time before restarting an unresponsive server (default: %(default)s)")
    parser.add_argument("--startup-timeout", type=positive_seconds, default=DEFAULT_STARTUP_TIMEOUT,
                        help="Time allowed for the server to start listening (default: %(default)s)")
    parser.add_argument("--failure-threshold", type=int,
                        help="Deprecated and ignored; use --unresponsive-grace instead")
    parser.add_argument("--server-python", type=Path,
                        help="Prepared server interpreter; no fallback to the watchdog runtime")
    args = parser.parse_args(argv)
    try:
        supervisor = Supervisor(args.http_url, args.state_dir,
            health_timeout=args.health_timeout, unresponsive_grace=args.unresponsive_grace,
            startup_timeout=args.startup_timeout,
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
        logger.info("Watchdog started endpoint=%s check_interval=%.1fs health_timeout=%.1fs "
                    "unresponsive_grace=%.1fs startup_grace=%.1fs", supervisor.url,
                    args.check_interval, args.health_timeout, args.unresponsive_grace, args.startup_timeout)
        if args.failure_threshold is not None:
            logger.warning("--failure-threshold is ignored; use --unresponsive-grace instead")
        while not stopped:
            supervisor.tick()
            time.sleep(args.check_interval)
    finally:
        supervisor.stop_owned_child()
        lock.close()
        logger.removeHandler(handler)
        handler.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
