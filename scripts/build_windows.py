# Project: FBW Recorder
# Repository: https://github.com/klusik/fbw_recorder
# File: scripts/build_windows.py
# Module Type: Windows packaging tool
# Purpose: Build and verify the x64 onedir installer and portable distribution.
# Responsibilities: Retain native smoke outcomes and cryptographic build evidence.
# Author: Rudolf Klusal
# License: GPL-3.0-only
# Packaging flow adapted from PHP Gallery winapp/build_installer.py.
# Copyright (c) 2026 Rudolf Klusal. Upstream MIT notice in licenses/.

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import struct
import subprocess
import sys
import sysconfig
import tempfile
import time
from importlib.metadata import distribution
from pathlib import Path
from typing import TypedDict
from zipfile import ZIP_DEFLATED, ZipFile

from fbw_recorder.collectors.simconnect_loader import (
    REFERENCE_SIMCONNECT_DLL_SHA256,
    REFERENCE_SIMCONNECT_SDK_VERSION,
)
from fbw_recorder.infrastructure.settings import RecorderSettings, load_settings, save_settings
from fbw_recorder.services.client import (
    RecorderClient,
    RecorderRejected,
    RecorderUnavailable,
)


ROOT = Path(__file__).resolve().parents[1]
APP_EXE = "FBWRecorder.exe"
WINDOWS_PLATFORM_PLUGIN = "qwindows.dll"
VERSION_PATTERN = re.compile(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)")
RUNTIME_PACKAGES = ("PySide6-Essentials", "shiboken6", "psutil", "PyInstaller")
CONVERTER_COMMIT = "9cc12dd9035b112a2acc45e98ef76643b1ce1079"
INNO_SETUP_VERSION = "7.1.1"
SIMCONNECT_SOURCE_COMMIT = "1888993de210d998c9ce11a31b3b2f2064b4df78"
SIMCONNECT_RUNTIME_RELATIVE_PATH = Path("runtime/simconnect/SimConnect.dll")
SIMCONNECT_INTERNAL_RELATIVE_PATH = Path("_internal") / SIMCONNECT_RUNTIME_RELATIVE_PATH

# Type: int. Units: seconds. Scope: one frozen or installed startup.
# Consumers: native smoke subprocess. Rationale: allow cold startup and
# connection to the independent worker within a predictable runner deadline.
SMOKE_TIMEOUT_SECONDS = 75

# Type: int. Units: seconds. Scope: Inno file-version lookup.
# Consumers: PowerShell version query. Rationale: Bound metadata inspection.
VERSION_QUERY_TIMEOUT_SECONDS = 30

# Type: float. Units: seconds. Scope: one stop acknowledgement.
# Consumers: package smoke. Rationale: wait for all collector owners and
# the SQLite writer to close before reinstalling over an active process.
STOP_WAIT_SECONDS = 45.0

# Type: float. Units: seconds. Scope: package smoke shutdown verification.
# Consumers: worker endpoint polling. Rationale: avoid busy polling.
STOP_POLL_INTERVAL_SECONDS = 0.1

# Type: int. Units: seconds. Scope: an install, reinstall or uninstall.
# Consumers: silent installer test. Rationale: bound native installer work
# without clipping typical unpacking of the onedir payload.
INSTALL_TIMEOUT_SECONDS = 180

# Type: int. Units: seconds. Scope: one native packaging child.
# Consumers: PyInstaller and Inno Setup. Rationale: terminate stalled builds
# while allowing native dependency collection and LZMA compression.
BUILD_TIMEOUT_SECONDS = 600


class PEMetadata(TypedDict):
    """Describe architecture fields from a validated Windows PE image."""

    machine: str
    optional_header: str
    machine_code: int
    optional_header_magic: int


def _read_pe_metadata(path: Path) -> PEMetadata:
    """Read and validate the machine and optional-header fields of a PE file.

    Args:
        path (Path): Executable or DLL to inspect.

    Returns:
        PEMetadata: Parsed PE machine and optional-header values.

    Raises:
        RuntimeError: If the input is not a bounded MZ/PE image.
    """
    image = path.read_bytes()
    if len(image) < 64 or image[:2] != b"MZ":
        raise RuntimeError(f"{path} is not a valid MZ image.")
    pe_offset = struct.unpack_from("<I", image, 0x3C)[0]
    coff_offset = pe_offset + 4
    optional_offset = coff_offset + 20
    if (
        pe_offset + 4 > len(image)
        or image[pe_offset:pe_offset + 4] != b"PE\0\0"
        or optional_offset + 2 > len(image)
    ):
        raise RuntimeError(f"{path} has an invalid PE header offset or signature.")
    machine_code = struct.unpack_from("<H", image, coff_offset)[0]
    optional_size = struct.unpack_from("<H", image, coff_offset + 16)[0]
    optional_header_magic = struct.unpack_from("<H", image, optional_offset)[0]
    if optional_size < 2 or optional_offset + optional_size > len(image):
        raise RuntimeError(f"{path} has an invalid optional-header size.")
    machine = {
        0x014C: "I386",
        0x8664: "AMD64",
        0xAA64: "ARM64",
    }.get(machine_code, "UNKNOWN")
    optional_header = {
        0x0107: "ROM",
        0x010B: "PE32",
        0x020B: "PE32+",
    }.get(optional_header_magic, "UNKNOWN")
    return {
        "machine": machine,
        "optional_header": optional_header,
        "machine_code": machine_code,
        "optional_header_magic": optional_header_magic,
    }


def _require_x64_pe(path: Path, role: str) -> PEMetadata:
    """Require a PE32+ AMD64 binary for the requested package role.

    Args:
        path (Path): Binary image to validate.
        role (str): Human-readable compiler, launcher or installer role.

    Returns:
        PEMetadata: Validated AMD64 PE32+ metadata.

    Raises:
        RuntimeError: If the binary architecture is not x64.
    """
    metadata = _read_pe_metadata(path)
    if metadata["machine"] != "AMD64" or metadata["optional_header"] != "PE32+":
        raise RuntimeError(
            f"{role} must be AMD64 PE32+, got {metadata['machine']} "
            f"{metadata['optional_header']}."
        )
    return metadata


def _validate_runtime() -> dict[str, object]:
    """Require the exact pinned non-free-threaded CPython x64 build.

    Returns:
        dict[str, object]: Runtime identity for the build manifest.

    Raises:
        RuntimeError: If the build Python differs from the checked-in pin.
    """
    pinned_version = (ROOT / ".python-version").read_text(encoding="utf-8").strip()
    free_threaded = bool(sysconfig.get_config_var("Py_GIL_DISABLED"))
    if (
        platform.python_implementation() != "CPython"
        or platform.python_version() != pinned_version
        or free_threaded
        or struct.calcsize("P") != 8
        or platform.machine().lower() not in ("amd64", "x86_64")
    ):
        raise RuntimeError(
            "Build with the exact non-free-threaded CPython x64 version in .python-version."
        )
    version = sys.version_info
    runtime_dll = f"python{version.major}{version.minor}.dll"
    return {
        "implementation": platform.python_implementation(),
        "version": pinned_version,
        "architecture": "x64",
        "free_threaded": False,
        "embedded_dll": runtime_dll,
    }


def _read_inno_setup_version(compiler: Path) -> str:
    """Read and validate the installed Inno Setup compiler engine version.

    Args:
        compiler (Path): Native ISCC executable.

    Returns:
        str: Version reported by ISCC.exe --version.

    Raises:
        RuntimeError: If the compiler cannot report the pinned version.
    """
    result = subprocess.run(
        [str(compiler), "--version"],
        check=False,
        capture_output=True,
        text=True,
        timeout=VERSION_QUERY_TIMEOUT_SECONDS,
    )
    if result.returncode != 0:
        raise RuntimeError(f"Could not inspect ISCC.exe version: {result.stderr.strip()}")
    compiler_version = result.stdout.strip()
    if compiler_version != INNO_SETUP_VERSION:
        raise RuntimeError(
            f"Expected Inno Setup {INNO_SETUP_VERSION}, got {compiler_version!r}."
        )
    return compiler_version


def _require_simconnect_dll(path: Path) -> PEMetadata:
    """Verify the checked-in SimConnect DLL or its packaged copy.

    Args:
        path (Path): Expected DLL location in the checkout or Windows payload.

    Returns:
        PEMetadata: Verified x64 PE metadata for the exact upstream file.

    Raises:
        RuntimeError: If the file is absent, differs from the pin, or is incompatible.
    """
    if not path.is_file() or _sha256(path) != REFERENCE_SIMCONNECT_DLL_SHA256:
        raise RuntimeError(f"Expected the pinned PHP Gallery SimConnect DLL at {path}.")
    return _require_x64_pe(path, "SimConnect runtime")


def _verify_simconnect(
    launch: list[str], report_path: Path, cwd: Path,
    expected_file: Path, expected_path: Path,
) -> dict[str, object]:
    """Run the application's native SimConnect load probe and validate evidence.

    Args:
        launch (list[str]): Executable and any fixed launcher arguments.
        report_path (Path): Temporary report path for the probe JSON.
        cwd (Path): Working directory used for runtime resolution.
        expected_file (Path): Exact absolute file the runtime must load.
        expected_path (Path): Safe package-relative path to record in the manifest.

    Returns:
        dict[str, object]: Non-sensitive native load metadata for the manifest.

    Raises:
        RuntimeError: If the probe fails, omits evidence, or loads another DLL.
    """
    completed = subprocess.run(
        [*launch, "--verify-simconnect", str(report_path)],
        cwd=cwd,
        check=False,
        timeout=SMOKE_TIMEOUT_SECONDS,
    )
    if not report_path.is_file():
        raise RuntimeError(
            f"SimConnect probe wrote no report (exit {completed.returncode})."
        )
    report = json.loads(report_path.read_text(encoding="utf-8"))
    if not isinstance(report, dict) or completed.returncode != 0:
        raise RuntimeError(f"SimConnect probe failed: {report}")
    if report.get("loaded") is not True:
        raise RuntimeError(f"The candidate did not load SimConnect: {report}")
    if str(report.get("sha256", "")).lower() != REFERENCE_SIMCONNECT_DLL_SHA256:
        raise RuntimeError("The loaded SimConnect DLL differs from the pinned PHP Gallery DLL.")
    for field in ("path", "origin", "architecture"):
        if not isinstance(report.get(field), str) or not report[field]:
            raise RuntimeError(f"SimConnect probe lacks {field} metadata.")
    if report["architecture"] != "x64":
        raise RuntimeError("The loaded SimConnect DLL is not reported as x64.")
    if "file_version" not in report:
        raise RuntimeError("SimConnect probe lacks its file_version field.")
    try:
        loaded_path = Path(str(report["path"])).resolve(strict=True)
        bundled_path = expected_file.resolve(strict=True)
    except (OSError, RuntimeError) as error:
        raise RuntimeError("SimConnect probe returned an invalid DLL path.") from error
    if loaded_path != bundled_path:
        raise RuntimeError(
            "The SimConnect probe must load the DLL from the expected package path."
        )
    file_version = report.get("file_version")
    if file_version is not None and not isinstance(file_version, str):
        raise RuntimeError("SimConnect file_version must be a string or null.")
    sdk_version = report.get("sdk_version")
    if sdk_version != REFERENCE_SIMCONNECT_SDK_VERSION:
        raise RuntimeError("SimConnect probe SDK version differs from the bundled version.")
    reason = report.get("reason")
    if not isinstance(reason, str):
        raise RuntimeError("SimConnect probe lacks its reason field.")
    return {
        "loaded": report["loaded"],
        "path": expected_path.as_posix(),
        "sha256": report["sha256"],
        "origin": report["origin"],
        "architecture": report["architecture"],
        "file_version": file_version,
        "sdk_version": sdk_version,
        "reason": reason,
    }


def _sha256(path: Path) -> str:
    """Hash a package file without loading it into memory.

    Args:
        path (Path): Regular artifact to read.

    Returns:
        str: Lowercase SHA-256 digest.
    """
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _run(arguments: list[str], timeout: int) -> None:
    """Run one checked packaging child with a bounded lifetime.

    Args:
        arguments (list[str]): Executable and its exact argument vector.
        timeout (int): Child process deadline in seconds.

    Returns:
        None: The subprocess completed with a zero exit status.
    """
    subprocess.run(arguments, check=True, cwd=ROOT, timeout=timeout)


def _smoke(launch: list[str], data: Path, report: Path) -> dict[str, object]:
    """Exercise the real window, recorder IPC and normal stop from a binary.

    Args:
        launch (list[str]): Exact source, frozen, or installed launch arguments.
        data (Path): Private test profile to hand to the recorder.
        report (Path): Fresh evidence file for this launch.

    Returns:
        dict[str, object]: Native startup and shutdown evidence.
    """
    try:
        checked = subprocess.run(
            [*launch, "--data-dir", str(data), "--smoke-result", str(report)],
            cwd=ROOT, timeout=SMOKE_TIMEOUT_SECONDS, check=False,
        )
    except subprocess.TimeoutExpired as error:
        progress = report.read_text(encoding="utf-8") if report.exists() else "before entry"
        raise RuntimeError(f"Native Qt startup timed out at {progress}") from error
    if not report.is_file():
        raise RuntimeError(f"The native smoke produced no evidence (exit {checked.returncode}).")
    evidence = json.loads(report.read_text(encoding="utf-8"))
    if (
        checked.returncode != 0
        or not isinstance(evidence, dict) or evidence.get("status") != "PASS"
        or not all(
            evidence.get(flag) is True
            for flag in ("window_shown", "poll_ok", "stop_acknowledged")
        )
    ):
        raise RuntimeError(f"The recorder did not pass native Qt and IPC smoke: {evidence}")
    deadline = time.monotonic() + STOP_WAIT_SECONDS
    endpoint = data / "worker.endpoint"
    while endpoint.exists() and time.monotonic() < deadline:
        time.sleep(STOP_POLL_INTERVAL_SECONDS)
    if endpoint.exists():
        raise RuntimeError("The recorder worker retained its endpoint after Stop.")
    return {**evidence, "worker_endpoint_removed": True}


def _install_smoke(installer: Path, work: Path) -> dict[str, object]:
    """Install, reopen, reinstall and uninstall without touching user data.

    Args:
        installer (Path): Newly compiled per-user installer executable.
        work (Path): Disposable workspace for profile and installation.

    Returns:
        dict[str, object]: Native launches, bundled DLL load and uninstall evidence.
    """
    installed = work / "Installed"
    profile = work / "InstalledProfile"
    profile.mkdir()
    sentinel = profile / "retained-flight.txt"
    sentinel.write_text("existing flight data", encoding="utf-8")
    install_command = [
        str(installer), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART",
        "/SP-", f"/DIR={installed}",
    ]

    _run(install_command, INSTALL_TIMEOUT_SECONDS)
    installed_exe = installed / APP_EXE
    installed_dll = installed / SIMCONNECT_INTERNAL_RELATIVE_PATH
    simconnect = _verify_simconnect(
        [str(installed_exe)], work / "installed-simconnect-probe.json", installed,
        installed_dll, SIMCONNECT_INTERNAL_RELATIVE_PATH,
    )
    result = _smoke([str(installed_exe)], profile, work / "installed-smoke.json")
    _run(install_command, INSTALL_TIMEOUT_SECONDS)
    if sentinel.read_text(encoding="utf-8") != "existing flight data":
        raise RuntimeError("Installer replacement changed the existing profile.")
    reopened = _smoke([str(installed_exe)], profile, work / "upgrade-smoke.json")
    uninstallers = sorted(installed.glob("unins*.exe"))
    if len(uninstallers) != 1:
        raise RuntimeError("Installer must register one uninstaller.")
    _run(
        [str(uninstallers[0]), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"],
        INSTALL_TIMEOUT_SECONDS,
    )
    if installed_exe.exists() or installed_dll.exists() or not sentinel.is_file():
        raise RuntimeError("Uninstall failed to remove application files and preserve data.")
    return {
        "installed": result,
        "in_place_reinstall": reopened,
        "uninstall_retained_data": True,
        "simconnect": {**simconnect, "uninstall_removed_dll": True},
    }


def _collect_notices(bundle: Path) -> None:
    """Copy installed dependency license files beside the frozen application.

    Args:
        bundle (Path): The new onedir root.

    Returns:
        None: Runtime notices are available alongside the executable.
    """
    for name in RUNTIME_PACKAGES:
        package = distribution(name)
        for entry in package.files or ():
            upper_name = entry.name.upper()
            if "LICENSE" in upper_name or upper_name.startswith("COPYING"):
                relative = Path(*entry.parts)
                if ".." in relative.parts:
                    continue
                target = bundle / "licenses" / name / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(package.locate_file(entry), target)
    shutil.copyfile(ROOT / "THIRD_PARTY_NOTICES.md", bundle / "THIRD_PARTY_NOTICES.md")
    shutil.copyfile(ROOT / "LICENSE", bundle / "LICENSE")


def _make_portable(bundle: Path, destination: Path) -> None:
    """Archive the same frozen files that were installed by Inno Setup.

    Args:
        bundle (Path): Frozen payload already exercised by native smoke.
        destination (Path): Temporary destination for the portable ZIP.

    Returns:
        None: The archive is complete and passes CRC verification.
    """
    with ZipFile(destination, "w", compression=ZIP_DEFLATED) as archive:
        for path in sorted(bundle.rglob("*")):
            if path.is_file():
                archive.write(path, Path(bundle.name) / path.relative_to(bundle))
    with ZipFile(destination) as archive:
        if archive.testzip() is not None:
            raise RuntimeError("Portable archive failed integrity verification.")


def _compile_installer(compiler: Path, version: str, bundle: Path,
                       output_directory: Path) -> tuple[Path, PEMetadata]:
    """Compile an x64 installer and verify its actual PE stub architecture.

    Args:
        compiler (Path): Pinned Inno Setup 7 x64 compiler.
        version (str): Application semantic version.
        bundle (Path): Exact onedir payload used by the installer.
        output_directory (Path): Isolated output directory for ISCC.

    Returns:
        tuple[Path, PEMetadata]: Installer path and validated PE metadata.

    Raises:
        RuntimeError: If ISCC does not emit an AMD64 PE32+ installer.
    """
    output_directory.mkdir(parents=True, exist_ok=True)
    _run(
        [
            str(compiler),
            f"/DAppVersion={version}",
            f"/DAppBundle={bundle}",
            f"/O{output_directory}",
            str(ROOT / "packaging/installer.iss"),
        ],
        BUILD_TIMEOUT_SECONDS,
    )
    installer = output_directory / f"FBWRecorder-{version}-Setup.exe"
    return installer, _require_x64_pe(installer, "Inno Setup installer stub")


def _probe_portable_archive(portable_archive: Path, work: Path) -> dict[str, object]:
    """Extract the finished portable archive and verify its bundled DLL.

    Args:
        portable_archive (Path): Exact portable distribution to retain.
        work (Path): Build workspace for extraction and probe output.

    Returns:
        dict[str, object]: Sanitized extracted portable probe evidence.
    """
    extraction_root = work / "SimConnect Portable Probe"
    extraction_root.mkdir()
    with ZipFile(portable_archive) as archive:
        archive.extractall(extraction_root)
    portable_executable = extraction_root / "FBWRecorder" / APP_EXE
    return _verify_simconnect(
        [str(portable_executable)],
        work / "portable-simconnect-probe.json",
        portable_executable.parent,
        portable_executable.parent / SIMCONNECT_INTERNAL_RELATIVE_PATH,
        SIMCONNECT_INTERNAL_RELATIVE_PATH,
    )


def _wait_for_worker_status(client: RecorderClient) -> dict[str, object]:
    """Poll a local worker until its authenticated status is available.

    Args:
        client (RecorderClient): Caller using the shared local IPC contract.

    Returns:
        dict[str, object]: First successful worker status reply.

    Raises:
        RuntimeError: If the worker does not answer within the stop window.
    """
    deadline = time.monotonic() + STOP_WAIT_SECONDS
    while time.monotonic() < deadline:
        try:
            return client.request("status")
        except (RecorderUnavailable, RecorderRejected):
            time.sleep(STOP_POLL_INTERVAL_SECONDS)
    raise RuntimeError("The legacy frozen worker did not answer authenticated IPC.")


def _start_frozen_worker(executable: Path, data_directory: Path) -> subprocess.Popen[bytes]:
    """Launch an installed frozen worker without creating a desktop window.

    Args:
        executable (Path): Frozen launcher from the installed application.
        data_directory (Path): Existing private recorder profile.

    Returns:
        subprocess.Popen[bytes]: Process handle for the recorder worker.
    """
    return subprocess.Popen(
        [str(executable), "--worker", "--data-dir", str(data_directory)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )


def _stop_frozen_worker(client: RecorderClient,
                        worker: subprocess.Popen[bytes],
                        data_directory: Path) -> None:
    """Stop a test worker and wait for endpoint removal and process exit.

    Args:
        client (RecorderClient): Authenticated client for the worker.
        worker (subprocess.Popen[bytes]): Worker process to stop.
        data_directory (Path): Private worker profile with its endpoint marker.

    Returns:
        None: The worker endpoint is removed and process has exited.

    Raises:
        RuntimeError: If worker shutdown exceeds the bounded wait interval.
    """
    client.request("stop")
    endpoint = data_directory / "worker.endpoint"
    deadline = time.monotonic() + STOP_WAIT_SECONDS
    while endpoint.exists() and time.monotonic() < deadline:
        time.sleep(STOP_POLL_INTERVAL_SECONDS)
    if endpoint.exists():
        raise RuntimeError("Frozen test worker did not remove its IPC endpoint.")
    try:
        worker.wait(timeout=STOP_WAIT_SECONDS)
    except subprocess.TimeoutExpired as error:
        raise RuntimeError("Frozen test worker process did not exit after Stop.") from error


def _terminate_frozen_worker(worker: subprocess.Popen[bytes]) -> None:
    """Clean up a disposable frozen worker after an earlier test failure.

    Args:
        worker (subprocess.Popen[bytes]): Test worker process to reap.

    Returns:
        None: The worker has exited or was forcibly stopped within the bound.
    """
    if worker.poll() is not None:
        return
    worker.terminate()
    try:
        worker.wait(timeout=STOP_WAIT_SECONDS)
    except subprocess.TimeoutExpired:
        worker.kill()
        worker.wait(timeout=STOP_WAIT_SECONDS)


def _exercise_previous_version_upgrade(
    previous_installer: Path,
    previous_installer_sha256: str,
    current_installer: Path,
    work: Path,
) -> dict[str, object]:
    """Update a genuine previous install while retaining profile evidence.

    Args:
        previous_installer (Path): Downloaded signed-off prior build artifact.
        previous_installer_sha256 (str): Expected exact prior installer digest.
        current_installer (Path): Newly compiled installer to apply in place.
        work (Path): Disposable build workspace.

    Returns:
        dict[str, object]: Update result and retained-data assertions.

    Raises:
        RuntimeError: If installer identity, worker IPC or data preservation fails.
    """
    actual_previous_hash = _sha256(previous_installer)
    if actual_previous_hash.lower() != previous_installer_sha256.lower():
        raise RuntimeError("Previous installer SHA-256 does not match the workflow input.")
    _read_pe_metadata(previous_installer)
    install_directory = work / "Previous Version Install"
    profile_directory = work / "Upgrade Profile"
    profile_directory.mkdir()
    seeded_settings = RecorderSettings(pre_seconds=1_777, post_seconds=444)
    save_settings(profile_directory, seeded_settings)
    settings_path = profile_directory / "settings.json"
    seeded_settings_bytes = settings_path.read_bytes()
    previous_install_command = [
        str(previous_installer), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART",
        "/SP-", f"/DIR={install_directory}",
    ]
    _run(previous_install_command, INSTALL_TIMEOUT_SECONDS)
    old_executable = install_directory / APP_EXE
    if not old_executable.is_file():
        raise RuntimeError("The previous installer did not install its frozen launcher.")
    legacy_worker = _start_frozen_worker(old_executable, profile_directory)
    client = RecorderClient(profile_directory)
    try:
        _wait_for_worker_status(client)
        marker_response = client.request(
            "mark", description="Installer update preservation fixture"
        )
        incident_value = marker_response.get("incident")
        if not isinstance(incident_value, dict):
            raise RuntimeError("Legacy worker did not return a marked incident.")
        incident_id = incident_value.get("id")
        session_id = incident_value.get("session_id")
        if not isinstance(incident_id, str) or not isinstance(session_id, str):
            raise RuntimeError("Legacy worker incident omitted its stable identifiers.")
        before_incidents = client.request("incidents").get("incidents")
        before_sessions = client.request("sessions").get("sessions")
        if (
            not isinstance(before_incidents, list)
            or not any(isinstance(row, dict) and row.get("id") == incident_id
                       for row in before_incidents)
            or not isinstance(before_sessions, list)
            or not any(isinstance(row, dict) and row.get("id") == session_id
                       for row in before_sessions)
        ):
            raise RuntimeError("Legacy worker failed to persist the update fixture.")
        _stop_frozen_worker(client, legacy_worker, profile_directory)
    finally:
        _terminate_frozen_worker(legacy_worker)
    _run(
        [
            str(current_installer), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART",
            "/SP-", f"/DIR={install_directory}",
        ],
        INSTALL_TIMEOUT_SECONDS,
    )
    if settings_path.read_bytes() != seeded_settings_bytes:
        raise RuntimeError("Installer update changed existing user settings.")
    updated_executable = install_directory / APP_EXE
    _smoke(
        [str(updated_executable)],
        profile_directory,
        work / "previous-version-update-smoke.json",
    )
    updated_worker = _start_frozen_worker(updated_executable, profile_directory)
    updated_client = RecorderClient(profile_directory)
    try:
        _wait_for_worker_status(updated_client)
        after_incidents = updated_client.request("incidents").get("incidents")
        after_sessions = updated_client.request("sessions").get("sessions")
        incidents_preserved = (
            isinstance(after_incidents, list)
            and any(isinstance(row, dict) and row.get("id") == incident_id
                    for row in after_incidents)
        )
        sessions_preserved = (
            isinstance(after_sessions, list)
            and any(isinstance(row, dict) and row.get("id") == session_id
                    for row in after_sessions)
        )
        settings_preserved = (
            settings_path.read_bytes() == seeded_settings_bytes
            and load_settings(profile_directory) == seeded_settings
        )
        _stop_frozen_worker(updated_client, updated_worker, profile_directory)
    finally:
        _terminate_frozen_worker(updated_worker)
    if not settings_preserved or not sessions_preserved or not incidents_preserved:
        raise RuntimeError("The actual previous-version update lost user data.")
    database_path = profile_directory / "recorder.sqlite3"
    if not database_path.is_file():
        raise RuntimeError("Updated installation removed the recorder database.")
    database_hash_before_uninstall = _sha256(database_path)
    uninstallers = sorted(install_directory.glob("unins*.exe"))
    if len(uninstallers) != 1:
        raise RuntimeError("Updated installation must register one uninstaller.")
    _run(
        [str(uninstallers[0]), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"],
        INSTALL_TIMEOUT_SECONDS,
    )
    if (
        not profile_directory.exists()
        or settings_path.read_bytes() != seeded_settings_bytes
        or not database_path.is_file()
        or _sha256(database_path) != database_hash_before_uninstall
    ):
        raise RuntimeError("Standard uninstall changed retained user data.")
    return {
        "status": "PASS",
        "previous_installer_sha256": actual_previous_hash,
        "settings_preserved": settings_preserved,
        "sessions_preserved": sessions_preserved,
        "incident_preserved": incidents_preserved,
        "database_preserved_after_uninstall": True,
    }


def build_windows(
    output: Path,
    compiler: Path,
    converter: Path | None,
    converter_source: Path | None,
    previous_installer: Path | None = None,
    previous_installer_sha256: str | None = None,
) -> None:
    """Assemble release files and install-test their exact bytes.

    Args:
        output (Path): Destination directory for verified artifacts.
        compiler (Path): Explicit Inno Setup compiler executable.
        converter (Path | None): Source-built current upstream FDR executable.
        converter_source (Path | None): Archive of its pinned corresponding source.
        previous_installer (Path | None): Optional previous installer for update testing.
        previous_installer_sha256 (str | None): Expected previous installer digest.

    Returns:
        None: Verified payloads and an exact build manifest are written.
    """
    runtime = _validate_runtime()
    if os.name != "nt":
        raise RuntimeError("Use Windows x64 CPython to build the installer.")
    if not compiler.is_file():
        raise RuntimeError("The explicit Inno Setup compiler is unavailable.")
    compiler_pe = _require_x64_pe(compiler, "Inno Setup compiler")
    compiler_version = _read_inno_setup_version(compiler)
    if (converter is None) != (converter_source is None):
        raise RuntimeError("Provide both a converter and its corresponding source.")
    if (previous_installer is None) != (previous_installer_sha256 is None):
        raise RuntimeError(
            "Supply both --previous-installer and its expected SHA-256, or neither."
        )
    if previous_installer_sha256 is not None and not re.fullmatch(
        r"[0-9a-fA-F]{64}", previous_installer_sha256
    ):
        raise RuntimeError("Previous installer SHA-256 must contain exactly 64 hex digits.")
    version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    if not VERSION_PATTERN.fullmatch(version):
        raise RuntimeError("VERSION must be a three-component semantic version.")
    if distribution("fbw-recorder").version != version:
        raise RuntimeError("The installed Python package version differs from VERSION.")
    source = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True, timeout=SMOKE_TIMEOUT_SECONDS
    ).strip()
    tree = subprocess.check_output(
        ["git", "rev-parse", "HEAD^{tree}"], cwd=ROOT, text=True,
        timeout=SMOKE_TIMEOUT_SECONDS,
    ).strip()
    _build_staged_windows_release(
        output,
        compiler,
        compiler_version,
        compiler_pe,
        runtime,
        converter,
        converter_source,
        previous_installer,
        previous_installer_sha256,
        version,
        source,
        tree,
    )


def _build_staged_windows_release(
    output: Path,
    compiler: Path,
    compiler_version: str,
    compiler_pe: PEMetadata,
    runtime: dict[str, object],
    converter: Path | None,
    converter_source: Path | None,
    previous_installer: Path | None,
    previous_installer_sha256: str | None,
    version: str,
    source: str,
    tree: str,
) -> None:
    """Build and qualify both Windows distributions from the bundled runtime.

    Args:
        output (Path): Destination directory for verified artifacts.
        compiler (Path): Pinned x64 Inno Setup compiler.
        compiler_version (str): Verified Inno Setup compiler engine version.
        compiler_pe (PEMetadata): Verified ISCC PE architecture.
        runtime (dict[str, object]): Validated pinned Python runtime metadata.
        converter (Path | None): Optional source-built FDR converter.
        converter_source (Path | None): Matching source archive for the converter.
        previous_installer (Path | None): Optional previous setup executable.
        previous_installer_sha256 (str | None): Expected previous setup digest.
        version (str): Current semantic application version.
        source (str): Exact source commit hash.
        tree (str): Exact source tree hash.

    Returns:
        None: Writes verified assets with the pinned SimConnect runtime.
    """
    source_dll = ROOT / SIMCONNECT_RUNTIME_RELATIVE_PATH
    _require_simconnect_dll(source_dll)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="fbw-package-", dir=output.parent) as temp:
        work = Path(temp)
        source_probe = _verify_simconnect(
            [sys.executable, "-m", "fbw_recorder"],
            work / "source-simconnect-probe.json",
            ROOT,
            source_dll,
            SIMCONNECT_RUNTIME_RELATIVE_PATH,
        )
        source_smoke = _smoke(
            [sys.executable, "-m", "fbw_recorder"], work / "source-profile",
            work / "source-smoke.json",
        )
        _run(
            [
                sys.executable,
                "-m",
                "PyInstaller",
                "--noconfirm",
                "--clean",
                "--distpath",
                str(work),
                "--workpath",
                str(work / "pyi"),
                str(ROOT / "packaging/fbw_recorder.spec"),
            ],
            BUILD_TIMEOUT_SECONDS,
        )
        bundle = work / "FBWRecorder"
        runtime_dll = str(runtime["embedded_dll"])
        if (
            not (bundle / APP_EXE).is_file()
            or not any(bundle.rglob(WINDOWS_PLATFORM_PLUGIN))
            or not (bundle / "_internal" / runtime_dll).is_file()
        ):
            raise RuntimeError("The frozen launcher, Python runtime or Qt plugin is missing.")
        launcher_pe = _require_x64_pe(bundle / APP_EXE, "PyInstaller launcher")
        runtime["embedded_pe"] = _require_x64_pe(
            bundle / "_internal" / runtime_dll, "Embedded CPython runtime"
        )
        bundled_dll = bundle / SIMCONNECT_INTERNAL_RELATIVE_PATH
        dll_pe = _require_simconnect_dll(bundled_dll)
        assets = work / "assets"
        assets.mkdir()
        _collect_notices(bundle)
        converter_details: dict[str, str] | None = None
        if converter is not None and converter_source is not None:
            tool_dir = bundle / "_internal" / "fbw_recorder" / "resources" / "fdr"
            tool_dir.mkdir(parents=True, exist_ok=True)
            tool = tool_dir / "fdr2csv.exe"
            shutil.copyfile(converter, tool)
            _run([str(tool), "--version"], SMOKE_TIMEOUT_SECONDS)
            converter_source_copy = assets / "fbw-fdr-converter-source.zip"
            shutil.copyfile(converter_source, converter_source_copy)
            converter_details = {
                "commit": CONVERTER_COMMIT,
                "binary_sha256": _sha256(tool),
                "source_archive": converter_source_copy.name,
            }

        frozen_probe = _verify_simconnect(
            [str(bundle / APP_EXE)],
            work / "frozen-simconnect-probe.json",
            bundle,
            bundled_dll,
            SIMCONNECT_INTERNAL_RELATIVE_PATH,
        )
        frozen_smoke = _smoke(
            [str(bundle / APP_EXE)], work / "profile", work / "frozen.json"
        )
        installer, installer_pe = _compile_installer(
            compiler, version, bundle, assets
        )
        installation = _install_smoke(installer, work)
        previous_upgrade: dict[str, object]
        if previous_installer is not None and previous_installer_sha256 is not None:
            previous_upgrade = _exercise_previous_version_upgrade(
                previous_installer,
                previous_installer_sha256,
                installer,
                work,
            )
        else:
            previous_upgrade = {
                "status": "SKIP",
                "reason": "No previous installer artifact was supplied.",
                "settings_preserved": False,
                "sessions_preserved": False,
                "incident_preserved": False,
            }
        portable_file = assets / f"FBWRecorder-{version}-portable.zip"
        _make_portable(bundle, portable_file)
        portable_probe = _probe_portable_archive(portable_file, work)
        for document in ("THIRD_PARTY_NOTICES.md", "PATCH_NOTES.md"):
            shutil.copyfile(ROOT / document, assets / document)
        eligible = {path.name: _sha256(path) for path in sorted(assets.iterdir())}
        if converter_details is not None and converter_details["source_archive"] not in eligible:
            raise RuntimeError("The matching FDR converter source archive is missing.")
        manifest = {
            "schema": 2,
            "version": version,
            "source": source,
            "tree": tree,
            "platform": platform.platform(),
            "python": platform.python_version(),
            "runtime": runtime,
            "tools": {name: distribution(name).version for name in RUNTIME_PACKAGES},
            "packaging": {
                "pyinstaller": {
                    "version": distribution("PyInstaller").version,
                    "mode": "onedir",
                    "launcher_pe": launcher_pe,
                },
                "inno_setup": {
                    "release_version": INNO_SETUP_VERSION,
                    "compiler_version": compiler_version,
                    "compiler_architecture": "x64",
                    "compiler_pe": compiler_pe,
                    "installer_stub_architecture": "x64",
                    "installer_pe": installer_pe,
                },
            },
            "signing": "unsigned",
            "converter": converter_details,
            "simconnect": {
                "distribution": "bundled",
                "source_commit": SIMCONNECT_SOURCE_COMMIT,
                "source_path": SIMCONNECT_RUNTIME_RELATIVE_PATH.as_posix(),
                "sha256": REFERENCE_SIMCONNECT_DLL_SHA256,
                "sdk_version": REFERENCE_SIMCONNECT_SDK_VERSION,
                "pe": dll_pe,
                "probes": {
                    "source": source_probe,
                    "frozen": frozen_probe,
                    "installed": installation["simconnect"],
                    "portable": portable_probe,
                },
            },
            "native_smoke": {
                "source": source_smoke,
                "frozen": frozen_smoke,
                "installed": installation["installed"],
                "in_place_reinstall": installation["in_place_reinstall"],
                "uninstall_retained_data": installation["uninstall_retained_data"],
                "previous_version_upgrade": previous_upgrade,
            },
            "assets": eligible,
        }
        manifest_file = assets / "BUILD.json"
        manifest_file.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        eligible[manifest_file.name] = _sha256(manifest_file)
        (assets / "SHA256SUMS.txt").write_text(
            "".join(f"{digest}  {filename}\n" for filename, digest in eligible.items()),
            encoding="ascii",
        )
        output.mkdir(exist_ok=True)
        for artifact in assets.iterdir():
            artifact.replace(output / artifact.name)


def main() -> int:
    """Parse packaging paths and run the Windows build.

    Returns:
        int: Zero after all native and integrity checks succeed.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--iscc", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=ROOT / "dist")
    parser.add_argument("--converter", type=Path)
    parser.add_argument("--converter-source", type=Path)
    parser.add_argument("--previous-installer", type=Path)
    parser.add_argument("--previous-installer-sha256")
    arguments = parser.parse_args()
    build_windows(
        arguments.output.resolve(), arguments.iscc.resolve(), arguments.converter,
        arguments.converter_source,
        arguments.previous_installer.resolve() if arguments.previous_installer else None,
        arguments.previous_installer_sha256,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
