# Project: FBW Recorder
# Repository: https://github.com/klusik/fbw_recorder
# File: tests/unit/fdr/test_analysis.py
# Module Type: Python test module
# Purpose: Guard FDR column availability and plotting bounds.
# Responsibilities: Verify analysis survives old and partial CSV schemas.
# Author: Rudolf Klusal
# License: GPL-3.0-only

"""Regression tests for the FDR analysis interface."""

import csv
import gzip
from pathlib import Path

import pytest

from fbw_recorder.analysis.fdr import (
    MAX_SERIES_POINTS,
    FdrError,
    analyze_csv,
    detect_version,
)


FIXTURE_DIRECTORY = Path(__file__).parents[2] / "fixtures" / "fdr"


def test_version_detection_reads_gzip_u64(tmp_path: Path) -> None:
    """Version comes from the decompressed little-endian format header.

    Args:
        tmp_path (Path): Pytest temporary directory.

    Returns:
        None: The version detection behavior is asserted.
    """
    source = tmp_path / "sample.fdr"
    source.write_bytes(gzip.compress((3_200_006).to_bytes(8, "little") + b"records"))
    assert detect_version(source) == 3_200_006


def test_unknown_format_is_rejected(tmp_path: Path) -> None:
    """Non-FBW inputs are reported as unsupported rather than guessed.

    Args:
        tmp_path (Path): Pytest temporary directory.

    Returns:
        None: The unsupported format behavior is asserted.
    """
    source = tmp_path / "unknown.fdr"
    source.write_bytes(b"not an FDR")
    with pytest.raises(FdrError, match="gzip-compressed"):
        detect_version(source)


def test_missing_columns_report_limited_analyses() -> None:
    """Older schemas produce explicit gaps without failing the report.

    Returns:
        None: Column absence and report shape are asserted.
    """
    report = analyze_csv(FIXTURE_DIRECTORY / "old_columns.csv")
    assert len(report["columns"]) == 2
    analyses = report["analyses"]
    assert len(analyses) == 11
    assert analyses[0]["available"] is False
    assert "ap_sm.output.enabled_AP2" in analyses[0]["missing"]
    assert analyses[1]["series"] == []


def test_series_preserve_source_semantics() -> None:
    """Input controls use simulator time and upstream normalized values.

    Returns:
        None: Series fields and values are asserted.
    """
    report = analyze_csv(FIXTURE_DIRECTORY / "analysis.csv")
    controller = report["analyses"][4]
    assert controller["available"] is True
    assert controller["series"][0] == {
        "name": "Elevator",
        "unit": "normalized",
        "x": [0.0, 1.0],
        "y": [0.1, 0.2],
    }


def test_analysis_reports_full_header_and_empty_series(tmp_path: Path) -> None:
    """Unsupported/empty schemas still include every original field name.

    Args:
        tmp_path (Path): Pytest temporary directory.

    Returns:
        None: Header preservation and availability are asserted.
    """
    source = tmp_path / "empty.csv"
    with source.open("w", encoding="utf-8", newline="") as handle:
        csv.writer(handle).writerow(["a", "b", "c"])
    report = analyze_csv(source)
    assert report["columns"] == ["a", "b", "c"]
    assert all(not item["available"] for item in report["analyses"])


def test_plot_vectors_are_bounded(tmp_path: Path) -> None:
    """Large files keep plotted points under the declared bound.

    Args:
        tmp_path (Path): Pytest temporary directory.

    Returns:
        None: The maximum plotted vector length is asserted.
    """
    source = tmp_path / "long.csv"
    with source.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["fbw.sim.time.simulation_time", "fbw.sim.data.simulation_rate", "fbw.sim.time.dt"])
        writer.writerows((index, 1, 0.1) for index in range(MAX_SERIES_POINTS + 1))
    report = analyze_csv(source)
    flight_time = report["analyses"][6]
    assert flight_time["available"] is True
    assert len(flight_time["series"][0]["x"]) == MAX_SERIES_POINTS


def test_current_converter_schema_maps_current_fields(tmp_path: Path) -> None:
    """Current flattened field names populate the same report categories.

    Args:
        tmp_path (Path): Pytest temporary directory.

    Returns:
        None: Current fields are mapped into bounded analysis series.
    """
    source = tmp_path / "current.csv"
    columns = [
        "base.simulation_time_s",
        "base.simulation_input_sidestick_pitch_pos",
        "base.simulation_input_sidestick_roll_pos",
        "base.simulation_input_rudder_pos",
        "base.simulation_rate",
        "base.simulation_delta_time_s",
    ]
    with source.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(columns)
        writer.writerow([0, 0.1, 0.2, -0.1, 1, 0.1])
    report = analyze_csv(source)
    controller = report["analyses"][4]
    assert controller["available"] is True
    assert controller["series"][0]["y"] == [0.1]
    assert report["analyses"][6]["available"] is True
