# Project: FBW Recorder
# Repository: https://github.com/klusik/fbw_recorder
# File: tests/gui/test_entrypoint_smoke.py
# Module Type: GUI Integration Test
# Purpose: Exercise application startup and recorder lifecycle end to end.
# Responsibilities: Verify the entry point, real worker IPC and normal stop.
# Author: Rudolf Klusal
# License: GPL-3.0-only
"""Subprocess smoke coverage for the installed desktop entry point."""

import json
import os
from pathlib import Path
import subprocess
import sys

# Type: int; Units: seconds; Scope: desktop subprocess test.
# Consumers: test_entrypoint_starts_window_and_stops_worker.
# Rationale: Bound the real IPC lifecycle under slower CI virtual displays.
SMOKE_TIMEOUT_SECONDS = 45


def test_entrypoint_starts_window_and_stops_worker(tmp_path: Path) -> None:
    """Run the real module entry point with its bounded smoke mode.

    Args:
        tmp_path (Path): pytest temporary directory for data and evidence.

    Returns:
        None: Asserts window, worker poll and stop evidence from the process.
    """
    repository_root = Path(__file__).resolve().parents[2]
    data_directory = tmp_path / "data"
    evidence_path = tmp_path / "desktop-smoke.json"
    environment = os.environ.copy()
    if sys.platform != "win32":
        environment["QT_QPA_PLATFORM"] = "offscreen"
        environment["XDG_CACHE_HOME"] = str(tmp_path / "font-cache")
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "fbw_recorder",
            "--data-dir",
            str(data_directory),
            "--smoke-result",
            str(evidence_path),
        ],
        cwd=repository_root,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
        timeout=SMOKE_TIMEOUT_SECONDS,
    )
    assert result.returncode == 0, result.stderr
    evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
    assert evidence["status"] == "PASS"
    assert evidence["window_shown"] is True
    assert evidence["poll_ok"] is True
    assert evidence["stop_acknowledged"] is True
