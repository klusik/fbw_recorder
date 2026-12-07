# Project: FBW Recorder
# Repository: https://github.com/klusik/fbw_recorder
# File: src/fbw_recorder/collectors/__init__.py
# Module Type: Collector Factory
# Purpose: Build the configured read-only diagnostic collectors.
# Responsibilities: Select platform collectors and their configuration.
# Author: Rudolf Klusal
# License: GPL-3.0-only
"""Compose optional platform diagnostic collectors."""

from pathlib import Path

from fbw_recorder.collectors.aircraft import (
    AircraftCollector,
    discover_msfs_package_roots,
)
from fbw_recorder.collectors.coherent import CoherentCollector
from fbw_recorder.collectors.fdr import (
    FdrArtifactCollector,
    discover_fbw_work_directories,
)
from fbw_recorder.collectors.performance import PerformanceCollector
from fbw_recorder.collectors.simbridge import SimBridgeCollector
from fbw_recorder.collectors.simconnect import SimConnectCollector
from fbw_recorder.collectors.windows import WindowsEventCollector
from fbw_recorder.infrastructure.settings import RecorderSettings
from fbw_recorder.models.records import Collector


def make_collectors(
    data_directory: Path,
    settings: RecorderSettings,
) -> list[Collector]:
    """Create enabled collectors in stable source order.

    Args:
        data_directory (Path): Recorder-owned bounded artifact directory.
        settings (RecorderSettings): Persisted source and work path choices.

    Returns:
        list[Collector]: Configured read-only collectors.
    """
    enabled = set(settings.enabled_sources)
    collectors: list[Collector] = []
    aircraft_roots = tuple(
        dict.fromkeys((*settings.work_directories, *discover_msfs_package_roots()))
    )
    if "simconnect" in enabled:
        collectors.append(SimConnectCollector(settings.simconnect_library))
    if "aircraft" in enabled:
        collectors.append(AircraftCollector(aircraft_roots))
    fdr_roots = tuple(
        dict.fromkeys((*settings.work_directories, *discover_fbw_work_directories()))
    )
    if "fdr" in enabled:
        collectors.append(
            FdrArtifactCollector(
                fdr_roots,
                data_directory / "artifacts" / "fdr",
                settings.disk_budget_bytes,
            )
        )
    if "performance" in enabled:
        collectors.append(PerformanceCollector(data_directory))
    if "simbridge" in enabled:
        collectors.append(SimBridgeCollector(settings.simbridge_directory))
    if "windows" in enabled:
        collectors.append(WindowsEventCollector())
    if "coherent" in enabled and settings.coherent_enabled:
        collectors.append(CoherentCollector())
    return collectors
