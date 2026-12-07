# Project: FBW Recorder
# Repository: https://github.com/klusik/fbw_recorder
# File: tests/replay/test_archive_replay.py
# Module Type: Replay Test
# Purpose: Exercise deterministic EFB incident persistence and archive export.
# Responsibilities: Verify snapshot timing, privacy, checksums and hostile ZIP handling.
# Author: Rudolf Klusal
# License: GPL-3.0-only

"""Cross-feature replay coverage for incident snapshots and support archives."""

import hashlib
import json
import os
import time
import zipfile
from pathlib import Path
from typing import Callable

import pytest
import psutil

from fbw_recorder.models.records import Observation
from fbw_recorder.repositories.storage import RecordingReader, RecordingStorage
from fbw_recorder.services.archive import (
    ArchiveError,
    export_recorded_incident,
    open_support_archive,
    support_archive_preview,
)

# Type: int; Units: nanoseconds per second; Scope: synthetic replay.
# Consumers: event clock construction. Rationale: deterministic clock scaling.
_NANOSECONDS_PER_SECOND = 1_000_000_000
# Type: int; Units: seconds; Scope: replay incident window.
# Consumers: pre/post incident coverage. Rationale: model requested evidence.
_REPLAY_PRE_SECONDS = 30 * 60
_REPLAY_POST_SECONDS = 5 * 60
# Type: int; Units: seconds; Scope: long replay workload.
# Consumers: replay loop. Rationale: exercise multi-hour ongoing persistence.
_REPLAY_TOTAL_SECONDS = 4 * 60 * 60
# Type: int; Units: events; Scope: full replay workload.
# Consumers: persistence and metric assertions. Rationale: one row per second.
_REPLAY_TOTAL_SAMPLE_COUNT = _REPLAY_TOTAL_SECONDS + 1
# Type: int; Units: events; Scope: one replay run.
# Consumers: archive assertions. Rationale: one observation per second.
_REPLAY_SAMPLE_COUNT = _REPLAY_PRE_SECONDS + _REPLAY_POST_SECONDS + 1
# Type: int; Units: monotonic nanoseconds; Scope: synthetic replay.
# Consumers: injected storage clock. Rationale: stable incident anchor.
_REPLAY_CLOCK_NS = 10_000_000_000_000


def test_efb_timeout_replay_exports_complete_window(
    tmp_path: Path,
    record_property: Callable[[str, object], None],
) -> None:
    """Replay a long synthetic flight and measure archive export work.

    Args:
        tmp_path (Path): Isolated recorder data and archive directory.
        record_property (Callable[[str, object], None]): Receives measurements.

    Returns:
        None: Assertions verify the complete deterministic replay artifact.
    """
    data_directory = tmp_path / "data"
    storage = RecordingStorage(
        data_directory,
        2 * 1024 * 1024 * 1024,
        monotonic_clock=lambda: _REPLAY_CLOCK_NS,
    )
    storage.start_session("replay-session", "2026-01-01T00:00:00Z")
    incident = storage.mark_incident(
        "efb-timeout",
        "2026-01-01T00:30:00Z",
        "Synthetic EFB liveness timeout",
        "anomaly",
        _REPLAY_PRE_SECONDS * _NANOSECONDS_PER_SECOND,
        _REPLAY_POST_SECONDS * _NANOSECONDS_PER_SECOND,
        None,
        monotonic_ns=_REPLAY_CLOCK_NS,
    )
    raw_directory = data_directory / "artifacts" / "fdr"
    raw_directory.mkdir(parents=True)
    raw_content = b"synthetic-private-fdr-sample"
    raw_path = raw_directory / "replay.fdr"
    raw_path.write_bytes(raw_content)
    (data_directory / "outside.fdr").write_bytes(b"must-not-be-included")
    process = psutil.Process(os.getpid())
    rss_before_bytes = process.memory_info().rss
    replay_start_seconds = -(_REPLAY_TOTAL_SECONDS - _REPLAY_POST_SECONDS)
    for offset_seconds in range(replay_start_seconds, _REPLAY_POST_SECONDS + 1):
        monotonic_ns = _REPLAY_CLOCK_NS + (
            offset_seconds * _NANOSECONDS_PER_SECOND
        )
        is_timeout = offset_seconds == 1
        payload = (
            {
                "reason": "confirmed synthetic EFB liveness timeout",
                "target": "EFB",
                "authorization": "Bearer do-not-export",
            }
            if is_timeout
            else {
                "role": "simulator",
                "pid": 4242,
                "cpu_percent": 37.5,
            }
        )
        if offset_seconds == -10:
            payload["artifact"] = "artifacts/fdr/replay.fdr"
        if offset_seconds == -9:
            payload["artifact"] = "artifacts/fdr/../../outside.fdr"
        storage.write_observation(
            Observation(
                "coherent" if is_timeout else "performance",
                "efb_liveness_timeout" if is_timeout else "process_performance",
                payload,
                severity="warning" if is_timeout else "info",
                quality="synthetic_replay",
                sim_time=float(offset_seconds),
                observed_utc="2026-01-01T00:30:00Z",
                observed_monotonic_ns=monotonic_ns,
            )
        )
    storage.update_source("coherent", "recording", "Synthetic replay", 0)
    storage.update_source("performance", "recording", "Synthetic replay", 0)
    source_statuses, total_event_count, database_size = storage.status()
    source_observation_count = sum(
        int(source.get("events", 0))
        for source in source_statuses
        if isinstance(source.get("events", 0), int)
    )
    dropped_count = sum(
        int(source.get("dropped", 0))
        for source in source_statuses
        if isinstance(source.get("dropped", 0), int)
    )
    reader = RecordingReader(data_directory)
    with reader.incident_snapshot(str(incident["id"])) as snapshot:
        persisted_timeout = next(
            row for row in snapshot.events
            if row.get("kind") == "efb_liveness_timeout"
        )
    persisted_payload = persisted_timeout.get("payload")
    assert isinstance(persisted_payload, dict)
    assert persisted_payload["authorization"] == "<redacted>"
    assert persisted_payload["reason"] == "confirmed synthetic EFB liveness timeout"
    storage.close()

    archive_path = tmp_path / "default.zip"
    export_started = time.perf_counter()
    export_recorded_incident(data_directory, "efb-timeout", archive_path)
    export_duration = time.perf_counter() - export_started
    imported = open_support_archive(archive_path)
    events = imported.read_events(_REPLAY_SAMPLE_COUNT + 1)
    record_property("replay_rows", len(events))
    record_property("replay_retained_rows", total_event_count)
    record_property("replay_observation_rows", source_observation_count)
    record_property("replay_database_bytes", database_size)
    record_property("replay_export_seconds", export_duration)
    rss_after_bytes = process.memory_info().rss
    record_property("replay_rss_before_bytes", rss_before_bytes)
    record_property("replay_rss_after_bytes", rss_after_bytes)
    record_property("replay_rss_delta_bytes", rss_after_bytes - rss_before_bytes)
    record_property("replay_dropped_rows", dropped_count)

    assert len(events) == _REPLAY_SAMPLE_COUNT
    assert total_event_count == _REPLAY_SAMPLE_COUNT
    assert source_observation_count == _REPLAY_TOTAL_SAMPLE_COUNT
    assert database_size > 0
    assert export_duration > 0
    assert dropped_count == 0
    timeout_events = [
        event for event in events if event.get("kind") == "efb_liveness_timeout"
    ]
    assert len(timeout_events) == 1
    assert timeout_events[0]["source"] == "coherent"
    assert all(
        event["source"] in {"coherent", "performance"} for event in events
    )
    event_payload = timeout_events[0]["payload"]
    assert isinstance(event_payload, dict)
    assert "authorization" not in event_payload
    assert event_payload["reason"] == "confirmed synthetic EFB liveness timeout"
    with zipfile.ZipFile(archive_path) as default_archive:
        assert "fdr/raw/0001.fdr" not in default_archive.namelist()
    preview = support_archive_preview(data_directory, str(incident["id"]))
    assert preview["event_count"] == _REPLAY_SAMPLE_COUNT

    raw_archive_path = tmp_path / "raw.zip"
    export_recorded_incident(
        data_directory,
        "efb-timeout",
        raw_archive_path,
        include_raw_fdr=True,
    )
    with zipfile.ZipFile(raw_archive_path) as raw_archive:
        assert raw_archive.read("fdr/raw/0001.fdr") == raw_content
        manifest = json.loads(raw_archive.read("manifest.json"))
        raw_entry = manifest["raw_fdr_files"][0]
        assert raw_entry["source_path"] == "artifacts/fdr/replay.fdr"
        assert raw_entry["sha256"] == hashlib.sha256(raw_content).hexdigest()
        assert manifest["raw_fdr_omitted_count"] == 1
        assert "fdr/raw/0002.fdr" not in raw_archive.namelist()
        assert manifest["raw_fdr_omitted_count"] == 1
        assert "fdr/raw/0002.fdr" not in raw_archive.namelist()


def test_archive_rejects_traversal_and_unsupported_schema(tmp_path: Path) -> None:
    """Reject unsafe paths and unsupported archive schema versions.

    Args:
        tmp_path (Path): Temporary location for malformed local ZIP fixtures.

    Returns:
        None: Malformed archives raise ArchiveError before content use.
    """
    traversal_path = tmp_path / "traversal.zip"
    with zipfile.ZipFile(traversal_path, "w") as archive:
        archive.writestr("../outside.txt", "no extraction should occur")
    with pytest.raises(ArchiveError):
        open_support_archive(traversal_path)

    fixture_path = Path(__file__).parents[1] / "fixtures" / "archive"
    fixture_cases = json.loads(
        (fixture_path / "adversarial_cases.json").read_text(encoding="utf-8")
    )
    unsafe_names = fixture_cases["unsafe_names"]
    assert isinstance(unsafe_names, list)
    for index, member_name in enumerate(unsafe_names):
        unsafe_path = tmp_path / f"unsafe-{index}.zip"
        with zipfile.ZipFile(unsafe_path, "w") as archive:
            archive.writestr(str(member_name), "unsafe")
        with pytest.raises(ArchiveError):
            open_support_archive(unsafe_path)
    unsupported_schemas = fixture_cases["unsupported_schemas"]
    assert isinstance(unsupported_schemas, list)
    for index, schema in enumerate(unsupported_schemas):
        schema_path = tmp_path / f"schema-{index}.zip"
        with zipfile.ZipFile(schema_path, "w") as archive:
            archive.writestr("timeline.jsonl", b"")
            archive.writestr(
                "manifest.json", json.dumps({"schema": schema})
            )
            archive.writestr("checksums.sha256", "")
        with pytest.raises(ArchiveError):
            open_support_archive(schema_path)


def test_archive_rejects_symlink_and_compression_bomb(tmp_path: Path) -> None:
    """Reject non-regular members and extreme declared compression ratios.

    Args:
        tmp_path (Path): Temporary location for hostile ZIP fixtures.

    Returns:
        None: Both hostile structures fail during validation.
    """
    symlink_path = tmp_path / "symlink.zip"
    symlink = zipfile.ZipInfo("link")
    symlink.create_system = 3
    symlink.external_attr = 0o120777 << 16
    with zipfile.ZipFile(symlink_path, "w") as archive:
        archive.writestr(symlink, "target")
    with pytest.raises(ArchiveError):
        open_support_archive(symlink_path)

    bomb_path = tmp_path / "compression-ratio.zip"
    with zipfile.ZipFile(bomb_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("filler", b"A" * 1_000_000)
    with pytest.raises(ArchiveError):
        open_support_archive(bomb_path)

    checksum_path = tmp_path / "checksum-mismatch.zip"
    expected_hash = "0" * 64
    manifest = {
        "schema": 1,
        "files": [{"path": "timeline.jsonl", "sha256": expected_hash}],
    }
    with zipfile.ZipFile(checksum_path, "w") as archive:
        archive.writestr("timeline.jsonl", b"{}\n")
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr(
            "checksums.sha256",
            f"{expected_hash}  timeline.jsonl\n",
        )
    with pytest.raises(ArchiveError):
        open_support_archive(checksum_path)
