# Project: FBW Recorder
# Repository: https://github.com/klusik/fbw_recorder
# File: tests/unit/collectors/test_simconnect_probe_cli.py
# Module Type: Unit Test
# Purpose: Verify the explicit SimConnect runtime verification command.
# Responsibilities: Check JSON metadata and loaded-result exit semantics.
# Author: Rudolf Klusal
# License: GPL-3.0-only
"""Exercise the probe CLI with deterministic native metadata doubles."""

import json
from pathlib import Path
import sys

from pytest import MonkeyPatch

from fbw_recorder import __main__ as app_main


def test_probe_cli_writes_exact_loaded_metadata_and_returns_success(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Persist actual DLL metadata and succeed only for a loaded library.

    Args:
        tmp_path (Path): Temporary report destination.
        monkeypatch (MonkeyPatch): Isolate process arguments and loader result.

    Returns:
        None: The report preserves exact provenance fields and exit status.
    """
    report_path = tmp_path / "simconnect.json"
    metadata = {
        "loaded": True,
        "origin": "PyInstaller runtime",
        "path": "C:/app/_internal/runtime/simconnect/SimConnect.dll",
        "architecture": "x64",
        "file_version": "10.0.62651.3",
        "sha256": "a" * 64,
        "sdk_version": "1.7.3",
        "reason": "",
    }
    monkeypatch.setattr(
        app_main,
        "probe_simconnect_runtime",
        lambda: metadata,
        raising=False,
    )
    monkeypatch.setattr(
        sys,
        "argv",
        ["fbw-recorder", "--verify-simconnect", str(report_path)],
    )

    status = app_main.main()

    assert status == 0
    assert json.loads(report_path.read_text(encoding="utf-8")) == metadata


def test_probe_cli_records_deterministic_absence_and_returns_failure(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Persist a missing-runtime result without pretending it was loaded.

    Args:
        tmp_path (Path): Temporary report destination.
        monkeypatch (MonkeyPatch): Isolate process arguments and loader result.

    Returns:
        None: The report retains the loader's unavailable metadata verbatim.
    """
    report_path = tmp_path / "missing.json"
    metadata = {
        "loaded": False,
        "origin": "",
        "path": "",
        "architecture": "unknown",
        "file_version": "",
        "sha256": "",
        "sdk_version": "",
        "reason": "No SimConnect.dll was found in the allowed local roots.",
    }
    monkeypatch.setattr(
        app_main,
        "probe_simconnect_runtime",
        lambda: metadata,
        raising=False,
    )
    monkeypatch.setattr(
        sys,
        "argv",
        ["fbw-recorder", "--verify-simconnect", str(report_path)],
    )

    status = app_main.main()

    assert status == 1
    assert json.loads(report_path.read_text(encoding="utf-8")) == metadata
