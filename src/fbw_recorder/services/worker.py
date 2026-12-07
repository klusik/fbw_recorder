# Project: FBW Recorder
# Repository: https://github.com/klusik/fbw_recorder
# File: src/fbw_recorder/services/worker.py
# Module Type: Service
# Purpose: Run the independent recorder worker and local command endpoint.
# Responsibilities: Collector ownership, bounded queues, IPC, and shutdown.
# Author: Rudolf Klusal
# License: GPL-3.0-only

"""Independent worker process for collector polling and durable recording."""

import hashlib
import json
import os
import secrets
import sqlite3
import socket
import threading
from datetime import datetime, timezone
from pathlib import Path
from queue import Empty, Full, Queue
from typing import Sequence

from fbw_recorder.infrastructure.settings import RecorderSettings
from fbw_recorder.models.records import (
    Collector, CollectorReport, CollectorState, Observation,
)
from fbw_recorder.repositories.storage import (
    MAX_OBSERVATION_BYTES, RecordingStorage, StorageCapacityError,
    StorageUnavailableError,
)

# Type: int. Units: bytes. Scope: IPC. Consumers: request and response framing.
# Rationale: bound local commands to a predictable memory size.
MAX_FRAME_BYTES = 1_048_576
# Type: int. Units: observations. Scope: one collector report.
# Consumers: queue admission. Rationale: bound individual report memory.
MAX_REPORT_OBSERVATIONS = 16
# Type: int. Units: reports. Scope: each collector. Consumers: owner threads.
# Rationale: bound transient report memory.
REPORT_QUEUE_CAPACITY = 32
# Type: float. Units: seconds. Scope: worker. Consumers: collector schedule.
# Rationale: responsive shutdown and sampling.
COLLECTOR_POLL_SECONDS = 0.25
# Type: float. Units: seconds. Scope: IPC. Consumers: local clients.
# Rationale: bound stalled peers.
CLIENT_READ_TIMEOUT_SECONDS = 2.0
# Type: int. Units: connections. Scope: one worker process.
# Consumers: IPC server. Rationale: cap concurrent client threads.
MAX_CLIENT_CONNECTIONS = 8


class WorkerServer:
    """Own the collector threads, storage, and authenticated socket server."""

    def __init__(
        self, data_directory: Path, collectors: Sequence[Collector],
        settings: RecorderSettings
    ) -> None:
        """Initialize a worker without starting its run loop.

        Args:
            data_directory (Path): Root directory for recorder data.
            collectors (Sequence[Collector]): Independently owned collectors.
            settings (RecorderSettings): Runtime storage and timing settings.

        Returns:
            None: The worker is initialized and ready to run.
        """
        self.data_directory = data_directory
        self.collectors = tuple(collectors)
        self.settings = settings
        self.storage = RecordingStorage(
            data_directory, settings.disk_budget_bytes,
            retention_seconds=settings.pre_seconds,
        )
        self.stop_event = threading.Event()
        self.reports: Queue[tuple[str, CollectorReport]] = Queue(
            maxsize=REPORT_QUEUE_CAPACITY
        )
        self.report_drops: dict[str, int] = {item.source: 0 for item in collectors}
        persisted_sources, _event_count, _storage_bytes = self.storage.status()
        self.source_drop_totals: dict[str, int] = {
            str(item["source"]): int(item["dropped"])
            for item in persisted_sources
        }
        for collector in collectors:
            self.source_drop_totals.setdefault(collector.source, 0)
        self.source_status_overrides: dict[str, dict[str, object]] = {}
        self.storage_stopped = False
        self.latest: dict[str, CollectorReport] = {}
        self.owner_threads: list[threading.Thread] = []
        self.server: socket.socket | None = None
        self.client_slots = threading.BoundedSemaphore(MAX_CLIENT_CONNECTIONS)
        self.token = self._load_token()
        self.port = _worker_port(data_directory)
        self.session_id = secrets.token_hex(16)
        self.recording = True

    def run(self) -> int:
        """Run collector ownership and IPC until explicit stop or termination.

        Returns:
            int: Process exit status, zero after clean shutdown.

        Raises:
            OSError: If the local worker endpoint cannot be bound.
        """
        self.session_id = self.storage.start_session(self.session_id, _utc_now())
        self.server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 0)
        self.server.bind(("127.0.0.1", self.port))
        self.server.listen(8)
        self.server.settimeout(0.25)
        self._write_endpoint()
        for collector in self.collectors:
            thread = threading.Thread(
                target=self._own_collector,
                args=(collector,),
                name=f"collector-{collector.source}",
                daemon=True,
            )
            self.owner_threads.append(thread)
            thread.start()
        try:
            while not self.stop_event.is_set():
                self._drain_reports()
                try:
                    connection, _address = self.server.accept()
                except TimeoutError:
                    continue
                if not self.client_slots.acquire(blocking=False):
                    connection.close()
                    continue
                thread = threading.Thread(
                    target=self._handle_connection,
                    args=(connection,),
                    daemon=True,
                )
                thread.start()
        finally:
            self.stop_event.set()
            for thread in self.owner_threads:
                thread.join(timeout=5.0)
                if thread.is_alive():
                    source = thread.name.removeprefix("collector-")
                    dropped = self.source_drop_totals.get(source, 0) + 1
                    self.source_drop_totals[source] = dropped
                    self.storage.update_source(
                        source, "degraded",
                        "Collector did not stop before worker shutdown deadline",
                        dropped,
                    )
                    self.storage.write_observation(Observation(
                        "recorder", "collector_shutdown_timeout",
                        {"source": source, "dropped": 1},
                        severity="warning", quality="observed",
                    ))
            self._drain_reports()
            self._flush_pending_losses()
            self.storage.finish_session(_utc_now())
            self.storage.close()
            if self.server is not None:
                self.server.close()
            self._remove_endpoint()
        return 0

    def _own_collector(self, collector: Collector) -> None:
        """Poll one collector serially on its dedicated owner thread.

        Args:
            collector (Collector): Collector owned by this thread.

        Returns:
            None: Reports are placed onto the bounded worker queue.
        """
        while not self.stop_event.is_set():
            try:
                report = collector.poll()
            except Exception as error:
                report = CollectorReport(
                    source=collector.source,
                    state=_unavailable_state(),
                    detail=f"Collector poll failed: {type(error).__name__}: {error}",
                )
            report = _bound_report(report)
            try:
                self.reports.put((collector.source, report), timeout=0.1)
            except Full:
                self.report_drops[collector.source] = (
                    self.report_drops.get(collector.source, 0)
                    + len(report.observations) + report.dropped
                )
            self.stop_event.wait(COLLECTOR_POLL_SECONDS)
        try:
            collector.close()
        except Exception as error:
            self.latest[collector.source] = CollectorReport(
                collector.source, _unavailable_state(),
                f"Collector close failed: {type(error).__name__}: {error}",
            )

    def _drain_reports(self) -> None:
        """Persist all currently queued collector results.

        Returns:
            None: Every drained observation is durably written or counted lost.
        """
        while True:
            try:
                source, report = self.reports.get_nowait()
            except Empty:
                return
            self.latest[source] = report
            newly_dropped = report.dropped + self.report_drops.get(source, 0)
            self.report_drops[source] = 0
            dropped = self.source_drop_totals.get(source, 0) + newly_dropped
            self.source_drop_totals[source] = dropped
            try:
                self.storage.update_source(
                    source, report.state.value, report.detail, dropped
                )
            except (StorageUnavailableError, StorageCapacityError, OSError, sqlite3.Error) as error:
                self._account_storage_drops(
                    source, len(report.observations),
                    f"Source status persistence failed: {error}",
                )
                self.storage_stopped = True
                self.recording = False
                self.stop_event.set()
                continue
            if self.storage_stopped:
                self._account_storage_drops(
                    source, len(report.observations),
                    "Recording stopped at the storage capacity limit",
                )
                continue
            for index, observation in enumerate(report.observations):
                try:
                    self._rotate_session_on_identity_change(observation)
                    if observation.source == "simconnect":
                        aircraft = observation.payload.get("aircraft")
                        simulator = observation.payload.get("simulator")
                        self.storage.set_identity(
                            aircraft if isinstance(aircraft, str) and aircraft else None,
                            simulator if isinstance(simulator, str) and simulator else None,
                        )
                    self.storage.write_observation(observation)
                    if observation.kind == "efb_liveness_timeout":
                        event_stamp = observation.observed_utc or _utc_now()
                        self.storage.mark_incident(
                            secrets.token_hex(16), event_stamp,
                            str(observation.payload.get("reason", "EFB liveness timeout")),
                            "anomaly",
                            int(self.settings.pre_seconds * 1_000_000_000),
                            int(self.settings.post_seconds * 1_000_000_000),
                            _automatic_request_id(observation),
                            observation.observed_monotonic_ns,
                        )
                except StorageCapacityError as error:
                    self._account_storage_drops(
                        source, len(report.observations) - index, str(error)
                    )
                    if error.exhausted or self.storage_stopped:
                        self.storage_stopped = True
                        self.recording = False
                        self.stop_event.set()
                        break
                except (StorageUnavailableError, OSError, sqlite3.Error) as error:
                    self._account_storage_drops(
                        source, len(report.observations) - index,
                        f"Persistence unavailable: {type(error).__name__}: {error}",
                    )
                    self.storage_stopped = True
                    self.recording = False
                    self.stop_event.set()
                    break
            if newly_dropped:
                loss = Observation(
                    "recorder", "collector_queue_loss",
                    {"source": source, "dropped": newly_dropped},
                    severity="warning", quality="observed",
                )
                try:
                    self.storage.write_observation(loss)
                except StorageCapacityError as error:
                    if error.exhausted:
                        self.storage_stopped = True
                        self.recording = False
                        self.stop_event.set()
                except (StorageUnavailableError, OSError, sqlite3.Error):
                    self.storage_stopped = True
                    self.recording = False
                    self.stop_event.set()

    def _account_storage_drops(
        self, source: str, dropped: int, detail: str
    ) -> None:
        """Count persistence losses and persist source health when possible.

        Args:
            source (str): Source whose event writes failed.
            dropped (int): Number of known events that could not be stored.
            detail (str): Human-readable capacity or availability reason.

        Returns:
            None: Loss counters and an in-memory status override are updated.
        """
        if dropped <= 0:
            return
        total = self.source_drop_totals.get(source, 0) + dropped
        self.source_drop_totals[source] = total
        state = "degraded"
        self.source_status_overrides[source] = {
            "source": source, "state": state, "detail": detail,
            "dropped": total,
        }
        try:
            self.storage.record_loss(source, dropped, detail)
        except StorageUnavailableError:
            self.storage_stopped = True
            self.recording = False
            self.stop_event.set()

    def _rotate_session_on_identity_change(
        self, observation: Observation
    ) -> None:
        """Split sessions on confirmed aircraft or simulator process changes.

        Args:
            observation (Observation): Fresh identity evidence from a collector.

        Returns:
            None: Current session continues or is closed and replaced.
        """
        identity_changed = False
        if observation.source == "simconnect":
            aircraft = observation.payload.get("aircraft")
            simulator = observation.payload.get("simulator")
            current_aircraft, current_simulator = self.storage.current_identity()
            identity_changed = (
                isinstance(aircraft, str) and bool(aircraft)
                and current_aircraft is not None and aircraft != current_aircraft
            ) or (
                isinstance(simulator, str) and bool(simulator)
                and current_simulator is not None and simulator != current_simulator
            )
        elif (
            observation.source == "performance"
            and observation.kind == "simulator_process"
        ):
            pid = observation.payload.get("pid")
            created = observation.payload.get("created")
            previous_pid, previous_created = self.storage.current_process_identity()
            identity_changed = (
                isinstance(pid, int) and pid > 0
                and isinstance(created, (int, float))
                and previous_pid is not None and previous_created is not None
                and (pid, float(created)) != (previous_pid, previous_created)
            )
        if identity_changed:
            self.session_id = self.storage.rotate_session(
                secrets.token_hex(16), _utc_now()
            )

    def _handle_connection(self, connection: socket.socket) -> None:
        """Authenticate and handle exactly one bounded IPC request.

        Args:
            connection (socket.socket): Accepted loopback connection.

        Returns:
            None: One JSON response is sent and the connection is closed.
        """
        connection.settimeout(CLIENT_READ_TIMEOUT_SECONDS)
        try:
            raw = _receive_frame(connection)
            request = json.loads(raw.decode("utf-8"))
            if not isinstance(request, dict) or not secrets.compare_digest(
                str(request.get("token", "")), self.token
            ):
                _send_frame(connection, {"ok": False, "error": "Authentication failed"})
                return
            command = request.get("command")
            arguments = request.get("arguments", {})
            if not isinstance(command, str) or not isinstance(arguments, dict):
                raise ValueError("Invalid request shape")
            result = self._command(command, arguments)
            _send_frame(connection, {"ok": True, "result": result})
        except (
            ValueError, KeyError, TypeError, OSError, sqlite3.Error,
            StorageCapacityError, StorageUnavailableError, json.JSONDecodeError,
        ) as error:
            try:
                _send_frame(connection, {"ok": False, "error": str(error)})
            except OSError:
                pass
        finally:
            connection.close()
            self.client_slots.release()

    def _flush_pending_losses(self) -> None:
        """Persist drops still pending when collectors stop producing reports.

        Returns:
            None: Pending queue and storage losses become visible in storage.
        """
        for source, pending in tuple(self.report_drops.items()):
            if pending <= 0:
                continue
            total = self.source_drop_totals.get(source, 0) + pending
            self.source_drop_totals[source] = total
            self.report_drops[source] = 0
            detail = "Reports dropped before worker shutdown"
            self.source_status_overrides[source] = {
                "source": source, "state": "degraded", "detail": detail,
                "dropped": total,
            }
            try:
                self.storage.record_loss(source, pending, detail)
                if not self.storage_stopped:
                    self.storage.write_observation(Observation(
                        "recorder", "collector_queue_loss",
                        {"source": source, "dropped": pending},
                        severity="warning", quality="observed",
                    ))
            except (StorageUnavailableError, StorageCapacityError, OSError, sqlite3.Error):
                self.storage_stopped = True

    def _command(self, command: str, arguments: dict[str, object]) -> dict[str, object]:
        """Dispatch the fixed recorder command set.

        Args:
            command (str): Requested supported command.
            arguments (dict[str, object]): Command parameters.

        Returns:
            dict[str, object]: JSON-safe command result.

        Raises:
            ValueError: If command or its arguments are invalid.
            KeyError: If a requested database row does not exist.
        """
        with self._command_lock:
            self._drain_reports()
            if command == "status":
                sources, event_count, storage_bytes = self.storage.status()
                for source in sources:
                    override = self.source_status_overrides.get(str(source["source"]))
                    if override is not None:
                        source.update(override)
                session = self.storage.command("sessions", {})["sessions"]
                current = session[-1] if session else {}
                identity = self.storage.current_identity()
                return {
                    "recording": self.recording,
                    "session_id": self.session_id,
                    "aircraft": identity[0], "simulator": identity[1],
                    "started_utc": current.get("started_utc"),
                    "sources": sources, "event_count": event_count,
                    "storage_bytes": storage_bytes, "recorder_pid": os.getpid(),
                    "storage_limit_bytes": self.settings.disk_budget_bytes,
                    "storage_pressure": self.storage.storage_pressure,
                }
            if command in ("events", "sessions", "incidents", "describe"):
                if command == "describe":
                    description = arguments.get("description")
                    sentry_id = arguments.get("sentry_id")
                    if not isinstance(description, str) or len(description) > 2000:
                        raise ValueError(
                            "description must be text of at most 2000 characters"
                        )
                    if sentry_id is not None and (
                        not isinstance(sentry_id, str) or len(sentry_id) > 200
                    ):
                        raise ValueError("sentry_id must be text of at most 200 characters")
                return self.storage.command(command, _json_object(arguments))
            if command == "mark":
                desc = arguments.get("description", "")
                request_id = arguments.get("request_id")
                if not isinstance(desc, str) or len(desc) > 2000:
                    raise ValueError("description must be text of at most 2000 characters")
                if request_id is not None and not isinstance(request_id, str):
                    raise ValueError("request_id must be text")
                incident = self.storage.mark_incident(
                    secrets.token_hex(16), _utc_now(), desc, "manual",
                    int(self.settings.pre_seconds * 1_000_000_000),
                    int(self.settings.post_seconds * 1_000_000_000), request_id,
                )
                return {"incident": incident}
            if command == "stop":
                self.recording = False
                self.stop_event.set()
                return {"stopping": True}
            raise ValueError("Unsupported recorder command")

    _command_lock = threading.RLock()

    def _load_token(self) -> str:
        """Load or atomically create the worker's local IPC secret.

        Returns:
            str: Hex encoded secret shared only with same-user clients.
        """
        path = self.data_directory / "worker.token"
        self.data_directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        if path.exists():
            return path.read_text(encoding="ascii").strip()
        token = secrets.token_hex(32)
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(descriptor, "w", encoding="ascii") as output:
            output.write(token)
        if os.name != "nt":
            path.chmod(0o600)
        return token

    def _write_endpoint(self) -> None:
        """Publish the loopback endpoint after successful socket binding.

        Returns:
            None: The endpoint descriptor is atomically replaced.
        """
        path = self.data_directory / "worker.endpoint"
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps({"port": self.port}), encoding="utf-8")
        os.replace(temporary, path)

    def _remove_endpoint(self) -> None:
        """Remove the endpoint descriptor during shutdown.

        Returns:
            None: Stale clients can no longer discover the stopped worker.
        """
        (self.data_directory / "worker.endpoint").unlink(missing_ok=True)


def run_worker(
    data_directory: Path, collectors: Sequence[Collector],
    settings: RecorderSettings
) -> int:
    """Run the recorder worker process.

    Args:
        data_directory (Path): Root directory for recorder data.
        collectors (Sequence[Collector]): Runtime collectors to own.
        settings (RecorderSettings): Runtime recorder configuration.

    Returns:
        int: Worker process exit code.
    """
    return WorkerServer(data_directory, collectors, settings).run()


def _receive_frame(connection: socket.socket) -> bytes:
    """Read one length-prefixed bounded request frame.

    Args:
        connection (socket.socket): Connected peer.

    Returns:
        bytes: Complete request payload.

    Raises:
        ValueError: If the frame is truncated or exceeds the size limit.
    """
    header = _receive_exact(connection, 4)
    size = int.from_bytes(header, "big")
    if not 0 < size <= MAX_FRAME_BYTES:
        raise ValueError("IPC frame size is invalid")
    return _receive_exact(connection, size)


def _receive_exact(connection: socket.socket, size: int) -> bytes:
    """Read a precise byte count or fail on a disconnected peer.

    Args:
        connection (socket.socket): Connected peer.
        size (int): Number of bytes to read.

    Returns:
        bytes: Requested bytes.

    Raises:
        ValueError: If the peer disconnects before sending all bytes.
    """
    chunks: list[bytes] = []
    remaining = size
    while remaining:
        chunk = connection.recv(remaining)
        if not chunk:
            raise ValueError("IPC peer disconnected mid-frame")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _send_frame(connection: socket.socket, response: dict[str, object]) -> None:
    """Send one bounded JSON response frame.

    Args:
        connection (socket.socket): Connected peer.
        response (dict[str, object]): JSON-compatible response.

    Returns:
        None: Encoded response is transmitted.

    Raises:
        ValueError: If response exceeds the frame limit.
    """
    payload = json.dumps(response, separators=(",", ":")).encode("utf-8")
    if len(payload) > MAX_FRAME_BYTES:
        raise ValueError("IPC response exceeds frame limit")
    connection.sendall(len(payload).to_bytes(4, "big") + payload)


def _worker_port(data_directory: Path) -> int:
    """Derive a stable high loopback port from a normalized data path.

    Args:
        data_directory (Path): Worker data location.

    Returns:
        int: TCP port in the user-space ephemeral range.
    """
    digest = hashlib.sha256(str(data_directory.resolve()).encode()).digest()
    return 40_000 + int.from_bytes(digest[:2], "big") % 20_000


def _utc_now() -> str:
    """Return the current UTC time as an ISO-8601 string.

    Returns:
        str: Current UTC timestamp with a Z suffix.
    """
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _automatic_request_id(observation: Observation) -> str:
    """Build a stable idempotency key for an automatic anomaly marker.

    Args:
        observation (Observation): Confirmed anomaly evidence.

    Returns:
        str: Stable key for retries of the same observation.
    """
    stamp = observation.observed_monotonic_ns or observation.observed_utc
    return f"auto:{observation.source}:{observation.kind}:{stamp or _utc_now()}"


def _json_object(value: dict[str, object]) -> dict[str, object]:
    """Validate command arguments as a bounded JSON object.

    Args:
        value (dict[str, object]): Decoded arguments mapping.

    Returns:
        dict[str, object]: Validated mapping.

    Raises:
        ValueError: If the arguments are not JSON serializable.
    """
    json.dumps(value)
    return value


def _bound_report(report: CollectorReport) -> CollectorReport:
    """Bound one collector report's observations and textual detail.

    Args:
        report (CollectorReport): Fresh report returned by one collector.

    Returns:
        CollectorReport: Report bounded by row and payload limits, with loss count.
    """
    eligible: list[tuple[int, int, Observation]] = []
    dropped = report.dropped
    priority = {"critical": 4, "error": 3, "warning": 2, "info": 1}
    for index, observation in enumerate(report.observations):
        encoded = json.dumps(
            observation.payload, separators=(",", ":")
        ).encode("utf-8")
        if len(encoded) > MAX_OBSERVATION_BYTES:
            dropped += 1
            continue
        eligible.append((priority.get(observation.severity, 0), index, observation))
    selected = sorted(
        sorted(eligible, key=lambda item: (-item[0], item[1]))[:MAX_REPORT_OBSERVATIONS],
        key=lambda item: item[1],
    )
    dropped += len(eligible) - len(selected)
    return CollectorReport(
        source=report.source,
        state=report.state,
        detail=report.detail[:1000],
        observations=tuple(item[2] for item in selected),
        dropped=dropped,
    )


def _unavailable_state() -> CollectorState:
    """Return the UNAVAILABLE enum for isolated collector failures.

    Returns:
        CollectorState: Collector unavailable state.
    """
    return CollectorState.UNAVAILABLE
