# Project: FBW Recorder
# Repository: https://github.com/klusik/fbw_recorder
# File: tests/unit/collectors/test_collectors.py
# Module Type: Unit Test
# Purpose: Verify bounded read-only collector behavior with local fixtures.
# Responsibilities: Cover package discovery, debugger availability, and FDR copies.
# Author: Rudolf Klusal
# License: GPL-3.0-only
"""Exercise collector behavior without requiring MSFS or Windows."""

import hashlib
import json
from pathlib import Path
import socket
from types import TracebackType
from types import SimpleNamespace
from typing import cast

from pytest import MonkeyPatch

from fbw_recorder.collectors.aircraft import (
    AircraftCollector,
    discover_msfs_package_roots,
)
from fbw_recorder.collectors.coherent import CoherentCollector
from fbw_recorder.collectors.fdr import (
    FdrArtifactCollector,
    discover_fbw_work_directories,
)
from fbw_recorder.collectors import simconnect
from fbw_recorder.collectors.performance import PerformanceCollector
from fbw_recorder.collectors.simbridge import SimBridgeCollector
from fbw_recorder.collectors.simconnect_transport import (
    SimulatorIdentity,
    SimConnectTransport,
)
from fbw_recorder.models.records import CollectorState


def test_msfs_package_discovery_and_metadata_do_not_claim_active_use(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Find known package roots and classify only FBW package manifests.

    Args:
        tmp_path (Path): Temporary filesystem root.
        monkeypatch (MonkeyPatch): Pytest environment patch fixture.

    Returns:
        None: Asserts installed metadata has no active-use claim.
    """
    local = tmp_path / "local"
    roaming = tmp_path / "roaming"
    store = (
        local
        / "Packages"
        / "Microsoft.Limitless_8wekyb3d8bbwe"
        / "LocalCache"
        / "Packages"
    )
    steam = roaming / "Microsoft Flight Simulator 2024" / "Packages"
    store_work = (
        local
        / "Packages"
        / "Microsoft.Limitless_8wekyb3d8bbwe"
        / "LocalState"
        / "packages"
        / "flybywire-aircraft-a320-neo"
        / "work"
    )
    steam_work = steam / "flybywire-aircraft-a380-842" / "work"
    store.mkdir(parents=True)
    steam.mkdir(parents=True)
    store_work.mkdir(parents=True)
    steam_work.mkdir(parents=True)
    community = store / "Community"
    package = community / "flybywire-aircraft-a320-neo"
    package.mkdir(parents=True)
    (package / "manifest.json").write_text(
        json.dumps(
            {
                "title": "FlyByWire Airbus A320neo",
                "package_name": "flybywire-aircraft-a320-neo",
                "package_version": "1.2.3",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setenv("APPDATA", str(roaming))

    roots = discover_msfs_package_roots()
    work_roots = discover_fbw_work_directories()
    report = AircraftCollector(roots).poll()

    assert store in roots
    assert steam in roots
    assert store_work in work_roots
    assert steam_work in work_roots
    assert report.state is CollectorState.RECORDING
    assert report.observations[0].payload["aircraft"] == "A32NX"
    assert report.observations[0].payload["active_aircraft"] is False
    assert report.observations[0].payload["version"] == "1.2.3"


def test_coherent_probe_only_reports_loopback_availability(
    monkeypatch: MonkeyPatch,
) -> None:
    """Keep successful debugger availability separate from EFB liveness.

    Args:
        monkeypatch (MonkeyPatch): Pytest socket patch fixture.

    Returns:
        None: Verifies the local-only endpoint evidence.
    """

    class SocketContext:
        """Represent one successful TCP connection context."""

        def __enter__(self) -> "SocketContext":
            """Return this fake socket context.

            Returns:
                SocketContext: The opened fake connection.
            """
            return self

        def __exit__(
            self,
            exception_type: type[BaseException] | None,
            exception: BaseException | None,
            traceback: TracebackType | None,
        ) -> None:
            """Close the fake context after the probe.

            Args:
                exception_type (type[BaseException] | None): Exception class.
                exception (BaseException | None): Exception instance.
                traceback (TracebackType | None): Exception traceback.

            Returns:
                None: Closes the fake socket context.
            """
            del exception_type, exception, traceback
            return None

    captured: list[tuple[str, int]] = []

    def connect(address: tuple[str, int], timeout: float) -> SocketContext:
        """Capture the requested address and return a fake connection.

        Args:
            address (tuple[str, int]): Loopback endpoint requested.
            timeout (float): Connect deadline.

        Returns:
            SocketContext: Successful fake local connection.
        """
        del timeout
        captured.append(address)
        return SocketContext()

    monkeypatch.setattr(socket, "create_connection", connect)
    report = CoherentCollector().poll()

    assert captured == [("127.0.0.1", 19999)]
    assert report.observations[0].payload["available"] is True
    assert report.observations[0].payload["efb_liveness_confirmed"] is False
    assert report.observations[0].kind == "coherent_endpoint_availability"


def test_coherent_probe_degrades_when_endpoint_is_unavailable(
    monkeypatch: MonkeyPatch,
) -> None:
    """Report an unavailable debugger without inventing a timeout anomaly.

    Args:
        monkeypatch (MonkeyPatch): Pytest socket patch fixture.

    Returns:
        None: Asserts unavailable endpoint state and evidence.
    """
    def fail_connect(address: tuple[str, int], timeout: float) -> None:
        """Raise the expected local socket error.

        Args:
            address (tuple[str, int]): Requested local endpoint.
            timeout (float): Connect deadline.

        Returns:
            None: Always raises the expected socket error.
        """
        del address, timeout
        raise OSError("connection refused")

    monkeypatch.setattr(socket, "create_connection", fail_connect)
    report = CoherentCollector().poll()

    assert report.state is CollectorState.UNAVAILABLE
    assert report.observations[0].payload["available"] is False
    assert report.observations[0].kind != "efb_liveness_timeout"


def test_fdr_copy_resumes_in_bounded_chunks_and_emits_relative_artifact(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Copy a stable recording over multiple small bounded poll chunks.

    Args:
        tmp_path (Path): Temporary source and recorder directories.
        monkeypatch (MonkeyPatch): Pytest constant patch fixture.

    Returns:
        None: Verifies the copy, integrity, and relative path contract.
    """
    source_root = tmp_path / "work"
    source_root.mkdir()
    source = source_root / "flight.fdr"
    source_content = b"FDR fixture" * 32
    source.write_bytes(source_content)
    artifact_directory = tmp_path / "data" / "artifacts" / "fdr"
    monkeypatch.setattr("fbw_recorder.collectors.fdr.FDR_STABLE_AGE_SECONDS", 0.0)
    monkeypatch.setattr("fbw_recorder.collectors.fdr.MAX_FDR_COPY_BYTES_PER_POLL", 64)
    monkeypatch.setattr("fbw_recorder.collectors.fdr.FDR_SCAN_INTERVAL_SECONDS", 0.0)
    collector = FdrArtifactCollector((source_root,), artifact_directory, 64 * 1024**2)

    reports = [collector.poll() for _ in range(6)]
    artifact_observations = [
        observation
        for report in reports
        for observation in report.observations
    ]

    assert len(artifact_observations) == 1
    artifact = artifact_observations[0].payload["artifact"]
    assert artifact == f"artifacts/fdr/{hashlib.sha256(source_content).hexdigest()}.fdr"
    assert (tmp_path / "data" / artifact).read_bytes() == source_content
    collector.close()


def test_simbridge_log_tail_reads_appends_and_detects_truncation(
    tmp_path: Path,
) -> None:
    """Tail only newly appended text and reset after file truncation.

    Args:
        tmp_path (Path): Temporary SimBridge profile root.

    Returns:
        None: Verifies the rotating text-log cursor behavior.
    """
    log_directory = tmp_path / "resources" / "logs"
    log_directory.mkdir(parents=True)
    log_path = log_directory / "fbw-simbridge-2026-12-07.log"
    log_path.write_bytes(b"first entry\n")
    collector = SimBridgeCollector(tmp_path)

    first = collector.poll()
    log_path.write_bytes(b"first entry\nsecond entry\n")
    second = collector.poll()
    log_path.write_bytes(b"new file\n")
    truncated = collector.poll()
    tails = [
        report.observations[-1].payload["text"]
        for report in (first, second, truncated)
        if report.observations[-1].kind == "simbridge_log_tail"
    ]

    assert tails == ["first entry\n", "second entry\n", "new file\n"]
    collector.close()


def test_performance_collector_reports_host_and_process_samples(
    tmp_path: Path,
) -> None:
    """Include host RAM and disk availability with recorder process metrics.

    Args:
        tmp_path (Path): Existing filesystem for free-space sampling.

    Returns:
        None: Asserts host and recorder snapshots are present.
    """
    report = PerformanceCollector(tmp_path).poll()
    observation_kinds = {row.kind for row in report.observations}

    assert report.state is CollectorState.RECORDING
    assert "host_resources" in observation_kinds
    assert "process_performance" in observation_kinds


def test_simconnect_is_unavailable_without_windows_or_user_dll() -> None:
    """Keep the native SDK absent state explicit on non-Windows hosts.

    Returns:
        None: Asserts no unprovided library is guessed or loaded.
    """
    transport = SimConnectTransport(windows_supported=False)
    report = simconnect.SimConnectCollector(transport=transport).poll()

    assert report.state is CollectorState.UNAVAILABLE
    assert "requires Windows" in report.detail


def test_simconnect_collector_maps_fresh_transport_samples() -> None:
    """Preserve identity, invalid telemetry, and duplicate suppression.

    Returns:
        None: The wrapper emits one identity and each telemetry sequence once.
    """
    transport = SimpleNamespace(
        connected=True,
        identity=SimulatorIdentity(
            "KittyHawk", "Microsoft Flight Simulator 2020", "MSFS", 2020,
            "11.0.282174.999", "11.0.62651.3",
        ),
        latest_title="FlyByWire Airbus A320neo",
        latest_telemetry=None,
        telemetry_sequence=0,
        last_telemetry_monotonic_ns=1,
    )
    collector = simconnect.SimConnectCollector(
        transport=cast(SimConnectTransport, transport)
    )
    identity = collector._observations()[0]
    assert identity.payload["aircraft"] == "A32NX"
    assert collector._observations() == ()

    transport.latest_telemetry = (
        52.0, 4.0, 30000.0, 250.0, 270.0, 240.0, 90.0, float("nan"), 1234.0,
    )
    transport.telemetry_sequence = 1
    telemetry = collector._observations()[0]
    assert telemetry.kind == "simconnect_telemetry"
    assert telemetry.quality == "invalid"
    assert telemetry.payload["VERTICAL SPEED"] is None
    assert telemetry.payload["invalid_fields"] == ["VERTICAL SPEED"]
    assert telemetry.sim_time == 1234.0
    assert collector._observations() == ()
