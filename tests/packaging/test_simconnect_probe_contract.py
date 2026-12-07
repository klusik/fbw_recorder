# Project: FBW Recorder
# Repository: https://github.com/klusik/fbw_recorder
# File: tests/packaging/test_simconnect_probe_contract.py
# Module Type: Packaging contract tests
# Purpose: Verify exact SimConnect probe metadata admission for native bundles.
# Responsibilities: Require real file hashes, package path, architecture, and version.
# Author: Rudolf Klusal
# License: GPL-3.0-only
"""Exercise the builder's pinned SimConnect probe admission contract."""

import hashlib
import json
import runpy
from pathlib import Path
import subprocess
from typing import Callable, cast

import pytest
from pytest import MonkeyPatch


ROOT = Path(__file__).resolve().parents[2]


def _verify_helper() -> tuple[dict[str, object], Callable[..., object]]:
    """Load the builder namespace and its SimConnect evidence validator.

    Returns:
        tuple[dict[str, object], Callable[..., object]]: Mutable namespace and
            probe validator used by packaging.
    """
    namespace = runpy.run_path(str(ROOT / "scripts/build_windows.py"))
    verify = cast(Callable[..., object], namespace["_verify_simconnect"])
    return namespace, verify


def test_windows_build_has_the_pinned_simconnect_input_in_its_checkout() -> None:
    """Verify the local binary input used by the Windows build.

    Returns:
        None: The tracked file matches the pinned hash and native PE format.
    """
    namespace = runpy.run_path(str(ROOT / "scripts/build_windows.py"))
    require_dll = cast(Callable[[Path], dict[str, object]], namespace["_require_simconnect_dll"])
    metadata = require_dll(ROOT / "runtime/simconnect/SimConnect.dll")
    assert metadata["machine"] == "AMD64"
    assert metadata["optional_header"] == "PE32+"


def test_probe_admission_pins_sha_and_records_actual_local_metadata(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Accept only the staged DLL's exact bytes and observed metadata.

    Args:
        tmp_path (Path): Temporary exact DLL and probe evidence paths.
        monkeypatch (MonkeyPatch): Replace only the native subprocess boundary.

    Returns:
        None: Evidence records the package path and actual file hash unchanged.
    """
    namespace, verify = _verify_helper()
    library = tmp_path / "SimConnect.dll"
    library.write_bytes(b"synthetic pinned runtime fixture")
    digest = hashlib.sha256(library.read_bytes()).hexdigest()
    verify.__globals__["REFERENCE_SIMCONNECT_DLL_SHA256"] = digest
    verify.__globals__["REFERENCE_SIMCONNECT_SDK_VERSION"] = "1.7.3"
    report_path = tmp_path / "probe.json"
    report = {
        "loaded": True,
        "origin": "PyInstaller runtime",
        "path": str(library.resolve()),
        "architecture": "x64",
        "file_version": "10.0.62651.3",
        "sha256": digest,
        "sdk_version": "1.7.3",
        "reason": "",
    }

    def run_probe(
        arguments: list[str],
        cwd: Path,
        check: bool,
        timeout: int,
    ) -> subprocess.CompletedProcess[str]:
        """Write the synthetic probe result at the requested report path.

        Args:
            arguments (list[str]): Probe command and report file arguments.
            cwd (Path): Expected caller working directory.
            check (bool): Whether the caller requested subprocess exceptions.
            timeout (int): Bounded child process deadline.

        Returns:
            subprocess.CompletedProcess[str]: Successful fake CLI process.
        """
        del cwd, check, timeout
        report_file = Path(arguments[-1])
        report_file.write_text(json.dumps(report), encoding="utf-8")
        return subprocess.CompletedProcess(arguments, 0)

    monkeypatch.setattr(subprocess, "run", run_probe)
    expected_package_path = Path("_internal/runtime/simconnect/SimConnect.dll")

    evidence = verify(
        ["FBWRecorder.exe"],
        report_path,
        tmp_path,
        library,
        expected_package_path,
    )

    assert evidence == {
        "loaded": True,
        "path": expected_package_path.as_posix(),
        "sha256": digest,
        "origin": "PyInstaller runtime",
        "architecture": "x64",
        "file_version": "10.0.62651.3",
        "sdk_version": "1.7.3",
        "reason": "",
    }


def test_probe_admission_rejects_a_fallback_path(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Reject an otherwise valid DLL hash when a different path was loaded.

    Args:
        tmp_path (Path): Temporary source and alternate DLL files.
        monkeypatch (MonkeyPatch): Replace the native process boundary.

    Returns:
        None: Package metadata cannot claim a different local fallback file.
    """
    namespace, verify = _verify_helper()
    expected_library = tmp_path / "bundled.dll"
    expected_library.write_bytes(b"expected staged bytes")
    fallback_library = tmp_path / "fallback.dll"
    fallback_library.write_bytes(b"different fallback bytes")
    digest = hashlib.sha256(expected_library.read_bytes()).hexdigest()
    verify.__globals__["REFERENCE_SIMCONNECT_DLL_SHA256"] = digest
    verify.__globals__["REFERENCE_SIMCONNECT_SDK_VERSION"] = "1.7.3"
    report_path = tmp_path / "probe.json"
    report_path.write_text(
        json.dumps(
            {
                "loaded": True,
                "origin": "SDK search path",
                "path": str(fallback_library.resolve()),
                "architecture": "x64",
                "file_version": "10.0.62651.3",
                "sha256": digest,
                "sdk_version": "1.7.3",
                "reason": "",
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *_args, **_kwargs: subprocess.CompletedProcess([], 0),
    )

    with pytest.raises(RuntimeError, match="expected package path"):
        verify(
            ["FBWRecorder.exe"],
            report_path,
            tmp_path,
            expected_library,
            Path("_internal/runtime/simconnect/SimConnect.dll"),
        )
