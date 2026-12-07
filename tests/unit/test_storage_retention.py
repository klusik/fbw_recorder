# Project: FBW Recorder
# Repository: https://github.com/klusik/fbw_recorder
# File: tests/unit/test_storage_retention.py
# Module Type: Unit test
# Purpose: Verify bounded SQLite retention and incident data protection.
# Responsibilities: Exercise pruning, sparse history, limits and loss accounting.
# Author: Rudolf Klusal
# License: GPL-3.0-only

"""Test SQLite retention, database quotas, and explicit drop accounting."""

from pathlib import Path

import pytest

import fbw_recorder.repositories.storage as storage_module
from fbw_recorder.models.records import Observation
from fbw_recorder.repositories.storage import (
    DETAIL_RETENTION_SECONDS,
    RecordingReader,
    RecordingStorage,
    StorageCapacityError,
    SnapshotLimitError,
)

# Type: int. Units: nanoseconds per second. Scope: storage fixtures.
# Consumers: deterministic event clocks. Rationale: model monotonic retention.
NANOSECONDS_PER_SECOND = 1_000_000_000


def test_time_retention_prunes_unpinned_rows_and_keeps_sparse_history(
    tmp_path: Path,
) -> None:
    """Prune old detail while keeping the lower-rate performance baseline.

    Args:
        tmp_path (Path): Isolated recorder data root.

    Returns:
        None: Expired details are pruned and sparse history remains available.
    """
    storage = RecordingStorage(
        tmp_path, 256 * 1024 * 1024,
        monotonic_clock=lambda: 10_000 * NANOSECONDS_PER_SECOND,
    )
    storage.start_session("retention-session", "2026-01-01T00:00:00Z")
    old_time = NANOSECONDS_PER_SECOND
    current_time = old_time + (DETAIL_RETENTION_SECONDS + 1) * NANOSECONDS_PER_SECOND
    storage.write_observation(Observation(
        "performance", "memory", {"working_set_bytes": 4096},
        observed_monotonic_ns=old_time,
    ))
    storage.write_observation(Observation(
        "performance", "memory", {"working_set_bytes": 8192},
        observed_monotonic_ns=current_time,
    ))

    deleted_events, deleted_history = storage.prune(current_time)
    assert deleted_events == 0
    assert deleted_history == 0
    with storage._lock:
        detail_count = storage._connection.execute(
            "SELECT COUNT(*) FROM events"
        ).fetchone()[0]
        history_count = storage._connection.execute(
            "SELECT COUNT(*) FROM history"
        ).fetchone()[0]
    assert detail_count == 1
    assert history_count == 2
    storage.close()


def test_incident_window_is_protected_from_size_eviction(tmp_path: Path) -> None:
    """Stop conservatively at the quota when every detail row is pinned.

    Args:
        tmp_path (Path): Isolated recorder data root.

    Returns:
        None: Quota remains bounded and the pinned incident stays complete.
    """
    storage = RecordingStorage(tmp_path, 20 * 1024 * 1024)
    storage.start_session("pinned-session", "2026-01-01T00:00:00Z")
    storage.mark_incident(
        "pinned-incident", "2026-01-01T00:00:00Z", "quota fixture", "manual",
        10**12, 10**12, None, 1_000_000_000,
    )
    stored = 0
    for index in range(1, 2000):
        try:
            storage.write_observation(Observation(
                "simbridge", "large_diagnostic", {"message": "x" * 14_000},
                observed_monotonic_ns=1_000_000_000 + index,
            ))
        except StorageCapacityError:
            break
        stored += 1
    assert stored > 0
    assert stored < 2000
    storage.record_loss("simbridge", 3, "quota reached")
    _sources, event_count, used = storage.status()
    assert event_count == stored
    assert used <= 20 * 1024 * 1024
    assert used <= storage.database_budget_bytes
    with RecordingReader(tmp_path).incident_snapshot("pinned-incident") as snapshot:
        events = list(snapshot.events)
        source = next(item for item in snapshot.sources if item["source"] == "simbridge")
    assert len(events) == stored
    assert source["dropped"] == 3
    assert source["state"] == "degraded"
    storage.close()


def test_incident_prevents_age_pruning_and_snapshot_limit_is_explicit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep marked evidence regardless of age and reject excessive snapshots.

    Args:
        tmp_path (Path): Isolated recorder data root.
        monkeypatch (pytest.MonkeyPatch): Isolated module policy override.

    Returns:
        None: Marked rows remain while snapshots fail explicitly at their cap.
    """
    storage = RecordingStorage(tmp_path, 512 * 1024 * 1024)
    storage.start_session("snapshot-session", "2026-01-01T00:00:00Z")
    anchor = 50_000 * NANOSECONDS_PER_SECOND
    storage.mark_incident(
        "large-incident", "2026-01-01T00:00:00Z", "long", "manual",
        10**12, 10**12, None, anchor,
    )
    for index in range(3):
        storage.write_observation(Observation(
            "windows", "diagnostic", {"message": str(index)},
            observed_monotonic_ns=anchor + index,
        ))
    storage.prune(anchor + (DETAIL_RETENTION_SECONDS + 1) * NANOSECONDS_PER_SECOND)
    monkeypatch.setattr(storage_module, "MAX_SNAPSHOT_EVENTS", 2)
    with RecordingReader(tmp_path).incident_snapshot("large-incident") as snapshot:
        with pytest.raises(SnapshotLimitError):
            list(snapshot.events)
    storage.close()
