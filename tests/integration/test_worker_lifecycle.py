# Project: FBW Recorder
# Repository: https://github.com/klusik/fbw_recorder
# File: tests/integration/test_worker_lifecycle.py
# Module Type: Integration test
# Purpose: Verify independent worker connection and lifecycle behavior.
# Responsibilities: Exercise authenticated IPC, stop, and storage recovery.
# Author: Rudolf Klusal
# License: GPL-3.0-only

"""Exercise the worker's local lifecycle using temporary private data roots."""

import threading
from pathlib import Path
from tempfile import TemporaryDirectory

from fbw_recorder.infrastructure.settings import RecorderSettings
from fbw_recorder.models.records import Observation
from fbw_recorder.repositories.storage import RecordingReader, RecordingStorage
from fbw_recorder.services.client import RecorderClient
from fbw_recorder.services.worker import WorkerServer


def test_authenticated_client_reconnects_and_stops_worker() -> None:
    """Verify repeated client instances reconnect to one live worker.

    Returns:
        None: Assertions pass when the client reconnects and stops the worker.
    """
    with TemporaryDirectory() as temporary_directory:
        data_directory = Path(temporary_directory)
        worker = WorkerServer(data_directory, (), RecorderSettings(enabled_sources=()))
        thread = threading.Thread(target=worker.run, daemon=True)
        thread.start()
        first_client = RecorderClient(data_directory)
        second_client = RecorderClient(data_directory)
        first_client.ensure_running()
        first_status = first_client.request("status")
        second_status = second_client.request("status")
        assert first_status["recorder_pid"] == second_status["recorder_pid"]
        assert second_client.request("mark", description="synthetic marker")["incident"]
        assert second_client.request("stop") == {"stopping": True}
        thread.join(timeout=5.0)
        assert not thread.is_alive()


def test_crash_reopen_resumes_the_unfinished_session() -> None:
    """Verify recovery preserves session identity after abrupt storage close.

    Returns:
        None: Assertions pass when observations and the session survive reopen.
    """
    with TemporaryDirectory() as temporary_directory:
        data_directory = Path(temporary_directory)
        first = RecordingStorage(data_directory, 10_000_000)
        session_id = first.start_session("session-before-crash", "2026-01-01T00:00:00Z")
        first.write_observation(Observation(
            "performance", "memory", {"used_bytes": 1024},
            observed_utc="2026-01-01T00:01:00Z", observed_monotonic_ns=60_000_000_000,
        ))
        first.close()

        recovered = RecordingStorage(data_directory, 10_000_000)
        recovered_id = recovered.start_session("new-worker-id", "2026-01-01T00:02:00Z")
        assert recovered_id == session_id
        incident = recovered.mark_incident(
            "incident-1", "2026-01-01T00:02:00Z", "recovery", "manual",
            120_000_000_000, 30_000_000_000, "retry-key", 60_000_000_000,
        )
        assert incident["session_id"] == session_id
        with RecordingReader(data_directory).incident_snapshot("incident-1") as snapshot:
            events = list(snapshot.events)
        assert len(events) == 1
        assert events[0]["payload"] == {"used_bytes": 1024}
        recovered.finish_session("2026-01-01T00:03:00Z")
        recovered.close()


def test_mark_request_id_is_idempotent() -> None:
    """Verify retrying a marker request does not create duplicates.

    Returns:
        None: Assertions pass when the first marker is returned on retry.
    """
    with TemporaryDirectory() as temporary_directory:
        storage = RecordingStorage(Path(temporary_directory), 10_000_000)
        storage.start_session("session", "2026-01-01T00:00:00Z")
        first = storage.mark_incident(
            "incident-a", "2026-01-01T00:01:00Z", "first", "manual",
            10, 10, "request-1", 1_000,
        )
        retry = storage.mark_incident(
            "incident-b", "2026-01-01T00:02:00Z", "retry", "manual",
            10, 10, "request-1", 2_000,
        )
        assert retry["id"] == first["id"]
        assert len(storage.command("incidents", {})["incidents"]) == 1
        storage.close()


def test_positive_identity_changes_split_sessions_but_input_loss_does_not(
    tmp_path: Path,
) -> None:
    """Keep reconnects together and split on observed process or aircraft change.

    Args:
        tmp_path (Path): Isolated recorder data root.

    Returns:
        None: Session identity changes only on positive changed evidence.
    """
    settings = RecorderSettings(enabled_sources=())
    worker = WorkerServer(tmp_path, (), settings)
    first_session = worker.storage.start_session(
        "first-session", "2026-01-01T00:00:00Z"
    )
    worker.session_id = first_session
    worker.storage.write_observation(Observation(
        "performance", "simulator_process", {"pid": 100, "created": 1.0},
        observed_monotonic_ns=1,
    ))
    worker.storage.set_identity("A32NX", "MSFS 2024")
    worker._rotate_session_on_identity_change(Observation(
        "simconnect", "identity", {"aircraft": "", "simulator": ""},
    ))
    assert worker.session_id == first_session
    worker._rotate_session_on_identity_change(Observation(
        "performance", "simulator_process", {"pid": None},
    ))
    assert worker.session_id == first_session

    worker._rotate_session_on_identity_change(Observation(
        "performance", "simulator_process", {"pid": 200, "created": 2.0},
    ))
    process_session = worker.session_id
    assert process_session != first_session
    worker.storage.set_identity("A32NX", "MSFS 2024")
    worker._rotate_session_on_identity_change(Observation(
        "simconnect", "identity", {"aircraft": "A380X", "simulator": "MSFS 2024"},
    ))
    assert worker.session_id != process_session
    worker.storage.close()
