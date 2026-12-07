# Project: FBW Recorder
# Repository: https://github.com/klusik/fbw_recorder
# File: tests/unit/collectors/test_simconnect_loader.py
# Module Type: Unit Test
# Purpose: Verify SimConnect runtime discovery and metadata without a simulator.
# Responsibilities: Cover deterministic absence, local resolution, PE inspection, and hashing.
# Author: Rudolf Klusal
# License: GPL-3.0-only
"""Exercise bounded SimConnect library discovery with synthetic local files."""

import hashlib
from pathlib import Path
import struct

from pytest import MonkeyPatch

from fbw_recorder.collectors import simconnect_loader


# Purpose: Keep PE fixtures below the loader's bounded header offset.
# Type: int. Units: bytes. Scope: synthetic PE test files.
# Consumers: _pe_fixture. Rationale: A conventional DOS stub offset exercises
# parsing while staying much smaller than the production size limit.
TEST_PE_HEADER_OFFSET_BYTES = 128


class _NativeExport:
    """Represent a configurable read-only SDK export without native code."""

    def __init__(self) -> None:
        """Initialize writable ctypes signature slots.

        Returns:
            None: The export fixture accepts signature configuration.
        """
        self.argtypes: list[object] | None = None
        self.restype: object | None = None

    def __call__(self, *arguments: object) -> int:
        """Return a successful HRESULT if a test invokes this export.

        Args:
            arguments (object): Native argument placeholders.

        Returns:
            int: Successful zero HRESULT.
        """
        del arguments
        return 0


def _pe_fixture(machine: int) -> bytes:
    """Build a minimal DOS and PE header for one architecture fixture.

    Args:
        machine (int): COFF machine value encoded in the PE header.

    Returns:
        bytes: Synthetic file bytes with no executable sections or payload.
    """
    data = bytearray(TEST_PE_HEADER_OFFSET_BYTES + 6)
    data[:2] = b"MZ"
    struct.pack_into("<I", data, 60, TEST_PE_HEADER_OFFSET_BYTES)
    data[TEST_PE_HEADER_OFFSET_BYTES:TEST_PE_HEADER_OFFSET_BYTES + 4] = b"PE\0\0"
    struct.pack_into("<H", data, TEST_PE_HEADER_OFFSET_BYTES + 4, machine)
    return bytes(data)


def test_loader_prefers_explicit_local_path_and_hashes_exact_file(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Resolve an explicitly selected file and expose its exact hash.

    Args:
        tmp_path (Path): Temporary directory for synthetic DLL files.
        monkeypatch (MonkeyPatch): Isolate ambient resolver configuration.

    Returns:
        None: The explicit file is first and its digest matches its bytes.
    """
    library = tmp_path / "SimConnect.dll"
    contents = _pe_fixture(0x8664)
    library.write_bytes(contents)
    monkeypatch.delenv(
        simconnect_loader.SIMCONNECT_DLL_ENVIRONMENT_VARIABLE,
        raising=False,
    )

    candidates = simconnect_loader.simconnect_library_candidates(library)
    metadata = simconnect_loader.inspect_simconnect_library(library)

    assert candidates[0] == ("explicit settings", library.resolve())
    assert simconnect_loader.resolve_simconnect_library(library) == library.resolve()
    assert metadata["architecture"] == "x64"
    assert metadata["sha256"] == hashlib.sha256(contents).hexdigest()
    assert metadata["path"] == str(library.resolve())
    assert metadata["reason"] == ""


def test_loader_marks_truncated_and_x86_images_without_loading_them(
    tmp_path: Path,
) -> None:
    """Reject malformed and wrong-architecture images as non-x64 metadata.

    Args:
        tmp_path (Path): Temporary directory for synthetic candidate files.

    Returns:
        None: Invalid images remain inspectable but never appear x64.
    """
    truncated = tmp_path / "truncated.dll"
    truncated.write_bytes(b"MZ" + bytes(8))
    x86 = tmp_path / "x86.dll"
    x86.write_bytes(_pe_fixture(0x014C))

    truncated_metadata = simconnect_loader.inspect_simconnect_library(truncated)
    x86_metadata = simconnect_loader.inspect_simconnect_library(x86)

    assert truncated_metadata["architecture"] == "unknown"
    assert x86_metadata["architecture"] == "x86"
    assert truncated_metadata["sha256"] == hashlib.sha256(
        truncated.read_bytes()
    ).hexdigest()


def test_frozen_simconnect_prefers_its_bundle_to_an_sdk_on_the_machine(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Prefer the packaged runtime during automatic SDK discovery.

    Args:
        tmp_path (Path): Temporary package and local SDK directories.
        monkeypatch (MonkeyPatch): Set frozen and SDK lookup locations.

    Returns:
        None: An installed SDK does not change the default bundled DLL choice.
    """
    frozen_root = tmp_path / "_internal"
    bundled = frozen_root / "runtime/simconnect/SimConnect.dll"
    sdk_root = tmp_path / "SDK"
    sdk = sdk_root / "SimConnect SDK/lib/SimConnect.dll"
    for path in (bundled, sdk):
        path.parent.mkdir(parents=True)
        path.write_bytes(b"DLL selection fixture")
    monkeypatch.setattr(simconnect_loader.sys, "_MEIPASS", str(frozen_root), raising=False)
    monkeypatch.setenv("MSFS2024_SDK", str(sdk_root))
    monkeypatch.delenv(simconnect_loader.SIMCONNECT_DLL_ENVIRONMENT_VARIABLE, raising=False)

    assert simconnect_loader.resolve_simconnect_library() == bundled.resolve()


def test_probe_reports_deterministic_absence_off_windows(
    monkeypatch: MonkeyPatch,
) -> None:
    """Report a bounded unavailable result without attempting native loading.

    Args:
        monkeypatch (MonkeyPatch): Force the non-Windows platform boundary.

    Returns:
        None: No SimConnect DLL or simulator is needed for an absence probe.
    """
    monkeypatch.setattr(simconnect_loader.os, "name", "posix")

    report = simconnect_loader.probe_simconnect_runtime()

    assert report == {
        "loaded": False,
        "origin": "",
        "path": "",
        "architecture": "unknown",
        "file_version": "",
        "sha256": "",
        "sdk_version": "",
        "reason": "Native SimConnect loading is Windows-only.",
    }


def test_native_loader_refuses_platform_before_loading(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Keep a local x64 DLL from reaching ctypes on non-Windows hosts.

    Args:
        tmp_path (Path): Temporary synthetic x64 DLL.
        monkeypatch (MonkeyPatch): Force the native platform boundary.

    Returns:
        None: Loading fails explicitly before a native loader call.
    """
    library = tmp_path / "SimConnect.dll"
    library.write_bytes(_pe_fixture(0x8664))
    monkeypatch.setattr(simconnect_loader.os, "name", "posix")

    try:
        simconnect_loader.load_simconnect_library(library)
    except simconnect_loader.SimConnectLibraryError as error:
        assert "requires Windows" in str(error)
    else:
        raise AssertionError("Non-Windows native loading unexpectedly succeeded.")


def test_native_exports_cover_only_read_only_sampling_calls() -> None:
    """Bind only connection and data-request exports used by telemetry reads.

    Returns:
        None: A minimal fake with no simulator-control exports is sufficient.
    """
    export_names = (
        "SimConnect_Open",
        "SimConnect_Close",
        "SimConnect_CallDispatch",
        "SimConnect_AddToDataDefinition",
        "SimConnect_RequestDataOnSimObject",
        "SimConnect_GetLastSentPacketID",
    )
    api = type(
        "ReadOnlyNativeAPI",
        (),
        {name: _NativeExport() for name in export_names},
    )()

    simconnect_loader._configure_exports(api)

    assert all(getattr(api, name).argtypes for name in export_names)
    assert not hasattr(api, "SimConnect_TransmitClientEvent")
    assert not hasattr(api, "SimConnect_SetDataOnSimObject")
    assert not hasattr(api, "SimConnect_SetInputEvent")
