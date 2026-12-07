# Project: FBW Recorder
# Repository: https://github.com/klusik/fbw_recorder
# File: src/fbw_recorder/services/client.py
# Module Type: Service
# Purpose: Launch, reconnect to, and command the recorder worker.
# Responsibilities: Detached startup and bounded authenticated local IPC.
# Author: Rudolf Klusal
# License: GPL-3.0-only

"""GUI-independent client for the independent recorder worker process."""

import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

from fbw_recorder.models.records import JsonObject, JsonValue
from fbw_recorder.services.worker import (
    CLIENT_READ_TIMEOUT_SECONDS, MAX_FRAME_BYTES, _receive_exact,
    _worker_port,
)

# Type: float. Units: seconds. Scope: client startup. Consumers: launch wait.
# Rationale: bound the user-visible startup wait.
STARTUP_TIMEOUT_SECONDS = 8.0
# Type: float. Units: seconds. Scope: client startup. Consumers: launch wait.
# Rationale: avoid busy polling.
STARTUP_RETRY_SECONDS = 0.1


class RecorderUnavailable(RuntimeError):
    """Indicate transport or worker startup failure."""


class RecorderRejected(RuntimeError):
    """Indicate a validated command rejected by the worker."""


class RecorderClient:
    """Start and communicate with the worker for one data directory."""

    _launch_lock = threading.Lock()

    def __init__(self, data_directory: Path) -> None:
        """Create a client bound to a recorder data directory.

        Args:
            data_directory (Path): Root directory containing recorder data.

        Returns:
            None: No process is started until ensure_running is called.
        """
        self.data_directory = data_directory
        self.port = _worker_port(data_directory)

    def ensure_running(self) -> None:
        """Start the worker if needed and wait for its endpoint.

        Returns:
            None: A responsive worker endpoint is available.

        Raises:
            RecorderUnavailable: If startup fails or times out.
        """
        if self._is_running():
            return
        with self._launch_lock:
            if self._is_running():
                return
            self.data_directory.mkdir(parents=True, exist_ok=True)
            launch_arguments = (
                [sys.executable, "--worker"]
                if getattr(sys, "frozen", False)
                else [sys.executable, "-m", "fbw_recorder", "--worker"]
            )
            launch_arguments.extend(["--data-dir", str(self.data_directory)])
            worker_environment = os.environ.copy()
            if getattr(sys, "frozen", False):
                worker_environment["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
            try:
                subprocess.Popen(
                    launch_arguments,
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL, close_fds=True,
                    env=worker_environment,
                    start_new_session=(os.name != "nt"),
                    creationflags=(
                        subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
                        if os.name == "nt" else 0
                    ),
                )
            except OSError as error:
                raise RecorderUnavailable(f"Could not start recorder worker: {error}") from error
            deadline = time.monotonic() + STARTUP_TIMEOUT_SECONDS
            while time.monotonic() < deadline:
                if self._is_running():
                    return
                time.sleep(STARTUP_RETRY_SECONDS)
        raise RecorderUnavailable("Recorder worker did not become ready")

    def request(self, command: str, **arguments: JsonValue) -> JsonObject:
        """Send one authenticated recorder command.

        Args:
            command (str): Fixed worker command name.
            arguments (JsonValue): JSON-compatible command parameters supplied
                Each keyword is a named parameter accepted by that command.

        Returns:
            JsonObject: Worker command result.

        Raises:
            RecorderUnavailable: If transport or framing fails.
            RecorderRejected: If the worker validates and rejects the command.
        """
        token_path = self.data_directory / "worker.token"
        if not token_path.exists():
            raise RecorderUnavailable("Recorder worker is not running")
        try:
            token = token_path.read_text(encoding="ascii").strip()
            payload = json.dumps({
                "token": token, "command": command, "arguments": arguments,
            }, separators=(",", ":")).encode("utf-8")
            if len(payload) > MAX_FRAME_BYTES:
                raise RecorderRejected("Request exceeds the IPC size limit")
            with socket.create_connection(
                ("127.0.0.1", self.port), timeout=CLIENT_READ_TIMEOUT_SECONDS
            ) as connection:
                connection.settimeout(CLIENT_READ_TIMEOUT_SECONDS)
                connection.sendall(len(payload).to_bytes(4, "big") + payload)
                length = int.from_bytes(_receive_exact(connection, 4), "big")
                if not 0 < length <= MAX_FRAME_BYTES:
                    raise RecorderUnavailable("Worker returned an invalid frame size")
                reply = json.loads(_receive_exact(connection, length).decode("utf-8"))
        except RecorderRejected:
            raise
        except (OSError, UnicodeError, ValueError, json.JSONDecodeError) as error:
            raise RecorderUnavailable(f"Recorder IPC failed: {error}") from error
        if not isinstance(reply, dict):
            raise RecorderUnavailable("Worker returned a malformed response")
        if reply.get("ok") is not True:
            message = reply.get("error", "Worker rejected the request")
            raise RecorderRejected(str(message))
        result = reply.get("result")
        if not isinstance(result, dict):
            raise RecorderUnavailable("Worker returned a malformed result")
        return result

    def _is_running(self) -> bool:
        """Check worker liveness using an authenticated status command.

        Returns:
            bool: True when a matching worker answers status.
        """
        try:
            return "recorder_pid" in self.request("status")
        except (RecorderUnavailable, RecorderRejected):
            return False
