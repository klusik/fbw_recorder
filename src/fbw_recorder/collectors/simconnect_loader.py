# Project: FBW Recorder
# Repository: https://github.com/klusik/fbw_recorder
# File: src/fbw_recorder/collectors/simconnect_loader.py
# Module Type: Native Library Loader
# Purpose: Resolve and inspect an authorized local SimConnect runtime.
# Responsibilities: Locate, validate, load, and report DLL provenance metadata.
# Author: Rudolf Klusal
# License: GPL-3.0-only
# Adapted from PHP Gallery develop, commit 1888993de210d998c9ce11a31b3b2f2064b4df78.
# Original routines: simconnect_location.py SimulatorInfo.from_open and resolver/
# architecture checks. PHP Gallery upstream is MIT licensed; see THIRD_PARTY_NOTICES.md.
"""Resolve the local SDK runtime without ambient PATH or cwd lookup."""

from dataclasses import dataclass
import ctypes
import hashlib
import os
from pathlib import Path
import sys
from typing import Protocol

from fbw_recorder.models.records import JsonObject

# Purpose: Bound the PE header scan used for DLL architecture metadata.
# Type: int. Units: bytes. Scope: one DLL inspection.
# Consumers: _pe_architecture. Rationale: Reject malformed oversized offsets.
MAX_PE_HEADER_OFFSET_BYTES = 1048576
# Purpose: Bound DLL size before hashing or native load.
# Type: int. Units: bytes. Scope: one SimConnect DLL.
# Consumers: inspect_simconnect_library and load_simconnect_library.
# Rationale: SimConnect runtime is small; avoid reading an arbitrary file.
MAX_SIMCONNECT_DLL_BYTES = 67108864
# Purpose: Bound version resource bytes read from the Windows version API.
# Type: int. Units: bytes. Scope: one DLL file-version query.
# Consumers: _windows_file_version. Rationale: Avoid unbounded resource allocation.
MAX_VERSION_RESOURCE_BYTES = 1048576
# Purpose: Use a fixed-size chunk for SHA-256 streaming.
# Type: int. Units: bytes. Scope: hashing one local DLL.
# Consumers: _sha256_file. Rationale: Constant memory while reading a bounded file.
DLL_HASH_CHUNK_BYTES = 1048576
# Purpose: Name the optional explicit SimConnect DLL environment override.
# Type: str. Units: environment variable. Scope: user process.
# Consumers: simconnect_library_candidates. Rationale: Avoid legacy ambiguous names.
SIMCONNECT_DLL_ENVIRONMENT_VARIABLE = "FBW_SIMCONNECT_DLL"
# Purpose: Identify one hash-verified reference runtime's SDK release.
# Type: str. Units: SDK semantic version. Scope: one reference DLL build.
# Consumers: _verified_sdk_version. Rationale: Do not infer version from filename.
REFERENCE_SIMCONNECT_DLL_SHA256 = "b10de7adf4c62e5f66c89dd6d01b64091bbbcec83411cfe191d6b85fbee61d15"
REFERENCE_SIMCONNECT_SDK_VERSION = "1.7.3"


class NativeFunction(Protocol):
    """Describe a ctypes export with mutable ABI signature metadata."""

    argtypes: list[object] | None
    restype: object

    def __call__(self, *arguments: object) -> int:
        """Invoke a native export with ABI-typed arguments.

        Args:
            arguments (object): Native values matching the configured ABI.

        Returns:
            int: The native HRESULT result.
        """
        ...


class SimConnectLibraryAPI(Protocol):
    """Describe the SDK exports needed by the diagnostic transport."""

    SimConnect_Open: NativeFunction
    SimConnect_Close: NativeFunction
    SimConnect_CallDispatch: NativeFunction
    SimConnect_AddToDataDefinition: NativeFunction
    SimConnect_RequestDataOnSimObject: NativeFunction
    SimConnect_GetLastSentPacketID: NativeFunction


@dataclass(frozen=True, slots=True)
class LoadedSimConnectLibrary:
    """Hold the loaded SDK DLL and verified local provenance metadata."""

    path: Path
    origin: str
    architecture: str
    file_version: str | None
    sha256: str
    dll: SimConnectLibraryAPI
    sdk_version: str | None = None


class SimConnectLibraryError(RuntimeError):
    """Report a missing, invalid, or incompatible local SimConnect DLL."""


class _VSFixedFileInfo(ctypes.Structure):
    """Read the fixed file-version fields returned by Windows version.dll."""

    _fields_ = [
        ("dwSignature", ctypes.c_uint32),
        ("dwStrucVersion", ctypes.c_uint32),
        ("dwFileVersionMS", ctypes.c_uint32),
        ("dwFileVersionLS", ctypes.c_uint32),
        ("dwProductVersionMS", ctypes.c_uint32),
        ("dwProductVersionLS", ctypes.c_uint32),
        ("dwFileFlagsMask", ctypes.c_uint32),
        ("dwFileFlags", ctypes.c_uint32),
        ("dwFileOS", ctypes.c_uint32),
        ("dwFileType", ctypes.c_uint32),
        ("dwFileSubtype", ctypes.c_uint32),
        ("dwFileDateMS", ctypes.c_uint32),
        ("dwFileDateLS", ctypes.c_uint32),
    ]


def simconnect_library_candidates(
    explicit_path: Path | None = None,
) -> tuple[tuple[str, Path], ...]:
    """Return ordered allowed locations for the local SimConnect runtime.

    Args:
        explicit_path (Path | None): User-selected DLL path, when configured.

    Returns:
        tuple[tuple[str, Path], ...]: Origin labels and absolute candidate paths.
    """
    candidates: list[tuple[str, Path]] = []
    if explicit_path is not None:
        candidates.append(("explicit settings", explicit_path))
    environment_path = os.environ.get(
        SIMCONNECT_DLL_ENVIRONMENT_VARIABLE,
        "",
    ).strip().strip('"')
    if environment_path:
        candidates.append(("environment override", Path(environment_path)))
    frozen_root = getattr(sys, "_MEIPASS", None)
    if frozen_root:
        candidates.append(
            (
                "PyInstaller runtime",
                Path(frozen_root) / "runtime" / "simconnect" / "SimConnect.dll",
            )
        )
    repository_root = Path(__file__).resolve().parents[3]
    candidates.append(
        (
            "source repository runtime",
            repository_root / "runtime" / "simconnect" / "SimConnect.dll",
        )
    )
    candidates.append(
        (
            "package runtime",
            Path(__file__).resolve().parent
            / "runtime"
            / "simconnect"
            / "SimConnect.dll",
        )
    )
    home = Path.home()
    sdk_suffix = Path("SimConnect SDK") / "lib" / "SimConnect.dll"
    for variable, label in (
        ("MSFS2024_SDK", "MSFS 2024 SDK environment root"),
        ("MSFS_SDK", "MSFS SDK environment root"),
    ):
        sdk_root = os.environ.get(variable, "").strip().strip('"')
        if sdk_root:
            candidates.append((label, Path(sdk_root) / sdk_suffix))
    for label, base in (
        ("MSFS 2024 SDK", home / "MSFS 2024 SDK"),
        ("MSFS SDK", home / "MSFS SDK"),
        (
            "MSFS 2024 SDK local install",
            home / "AppData" / "Local" / "Programs" / "MSFS 2024 SDK",
        ),
        (
            "MSFS SDK local install",
            home / "AppData" / "Local" / "Programs" / "MSFS SDK",
        ),
    ):
        candidates.append((label, base / sdk_suffix))
    for label, base in (
        ("C drive MSFS 2024 SDK", Path("C:/MSFS 2024 SDK")),
        ("C drive MSFS SDK", Path("C:/MSFS SDK")),
    ):
        candidates.append((label, base / sdk_suffix))
    for variable, family in (
        ("ProgramFiles", "Program Files"),
        ("ProgramFiles(x86)", "Program Files x86"),
    ):
        program_files = os.environ.get(variable, "").strip()
        if not program_files:
            continue
        program_root = Path(program_files)
        for sdk_name in ("MSFS 2024 SDK", "MSFS SDK"):
            candidates.append(
                (
                    f"{family} {sdk_name}",
                    program_root / sdk_name / sdk_suffix,
                )
            )
    unique: list[tuple[str, Path]] = []
    seen: set[Path] = set()
    for label, candidate in candidates:
        resolved = candidate.expanduser().resolve(strict=False)
        if resolved not in seen:
            seen.add(resolved)
            unique.append((label, resolved))
    return tuple(unique)


def resolve_simconnect_library(
    explicit_path: Path | None = None,
) -> Path | None:
    """Resolve the first existing DLL from explicit and approved local roots.

    Args:
        explicit_path (Path | None): User-selected DLL path, if configured.

    Returns:
        Path | None: Absolute existing DLL path, or None when no candidate exists.
    """
    for _origin, candidate in simconnect_library_candidates(explicit_path):
        if candidate.is_file():
            return candidate
    return None


def inspect_simconnect_library(path: Path) -> JsonObject:
    """Return bounded architecture, file-version, and hash metadata.

    Args:
        path (Path): Candidate SimConnect DLL path.

    Returns:
        JsonObject: Safe metadata with empty strings for unavailable values.
    """
    resolved = path.expanduser().resolve(strict=False)
    try:
        size = resolved.stat().st_size
    except OSError as error:
        return {
            "path": str(resolved),
            "architecture": "unknown",
            "file_version": "",
            "sdk_version": "",
            "sha256": "",
            "reason": f"Unable to inspect DLL: {type(error).__name__}.",
        }
    if size > MAX_SIMCONNECT_DLL_BYTES:
        return {
            "path": str(resolved),
            "architecture": "unknown",
            "file_version": "",
            "sdk_version": "",
            "sha256": "",
            "reason": "DLL exceeds the supported inspection size.",
        }
    architecture = _pe_architecture(resolved)
    try:
        digest = _sha256_file(resolved)
    except OSError as error:
        return {
            "path": str(resolved),
            "architecture": architecture,
            "file_version": "",
            "sdk_version": "",
            "sha256": "",
            "reason": f"Unable to hash DLL: {type(error).__name__}.",
        }
    return {
        "path": str(resolved),
        "architecture": architecture,
        "file_version": _windows_file_version(resolved) or "",
        "sdk_version": _verified_sdk_version(digest) or "",
        "sha256": digest,
        "reason": "",
    }


def load_simconnect_library(path: Path) -> LoadedSimConnectLibrary:
    """Load a verified x64 DLL and bind the official SDK exports.

    Args:
        path (Path): Explicit or automatically resolved DLL path.

    Returns:
        LoadedSimConnectLibrary: Native library and provenance metadata.

    Raises:
        SimConnectLibraryError: The platform, file, architecture, size, hash,
            or required exports are unsupported.
    """
    if os.name != "nt":
        raise SimConnectLibraryError("SimConnect native loading requires Windows.")
    metadata = inspect_simconnect_library(path)
    architecture = str(metadata["architecture"])
    if architecture != "x64":
        raise SimConnectLibraryError(
            f"SimConnect.dll architecture is {architecture}; x64 is required."
        )
    if metadata["reason"]:
        raise SimConnectLibraryError(str(metadata["reason"]))
    resolved = Path(str(metadata["path"]))
    try:
        dll = ctypes.WinDLL(str(resolved))
        _configure_exports(dll)
    except (OSError, AttributeError, ValueError) as error:
        raise SimConnectLibraryError(
            f"Unable to load required SimConnect exports: {type(error).__name__}."
        ) from error
    origin = _origin_for_path(resolved)
    return LoadedSimConnectLibrary(
        resolved,
        origin,
        architecture,
        str(metadata["file_version"]) or None,
        str(metadata["sha256"]),
        dll,
        _verified_sdk_version(str(metadata["sha256"])),
    )


def probe_simconnect_runtime() -> JsonObject:
    """Load the resolved runtime without opening or requiring the simulator.

    Returns:
        JsonObject: Bounded actual-load status and DLL provenance metadata.
    """
    if os.name != "nt":
        return {
            "loaded": False,
            "origin": "",
            "path": "",
            "architecture": "unknown",
            "file_version": "",
            "sdk_version": "",
            "sha256": "",
            "reason": "Native SimConnect loading is Windows-only.",
        }
    path = resolve_simconnect_library()
    if path is None:
        return {
            "loaded": False,
            "origin": "",
            "path": "",
            "architecture": "unknown",
            "file_version": "",
            "sdk_version": "",
            "sha256": "",
            "reason": "No SimConnect.dll was found in the allowed local roots.",
        }
    try:
        loaded = load_simconnect_library(path)
    except SimConnectLibraryError as error:
        metadata = inspect_simconnect_library(path)
        metadata.update(
            {
                "loaded": False,
                "origin": _origin_for_path(path),
                "reason": str(error),
            }
        )
        return metadata
    return {
        "loaded": True,
        "origin": loaded.origin,
        "path": str(loaded.path),
        "architecture": loaded.architecture,
        "file_version": loaded.file_version or "",
        "sdk_version": loaded.sdk_version or "",
        "sha256": loaded.sha256,
        "reason": "",
    }


def _pe_architecture(path: Path) -> str:
    """Read the bounded PE header and identify its machine architecture.

    Args:
        path (Path): Candidate executable image.

    Returns:
        str: x64, x86, arm64, or unknown for invalid/unreadable headers.
    """
    try:
        with path.open("rb") as stream:
            dos_header = stream.read(64)
            if len(dos_header) < 64 or dos_header[:2] != b"MZ":
                return "unknown"
            offset = int.from_bytes(dos_header[60:64], "little")
            if offset > MAX_PE_HEADER_OFFSET_BYTES:
                return "unknown"
            stream.seek(offset)
            pe_header = stream.read(6)
    except OSError:
        return "unknown"
    if len(pe_header) != 6 or pe_header[:4] != b"PE\0\0":
        return "unknown"
    machine = int.from_bytes(pe_header[4:6], "little")
    return {0x8664: "x64", 0x14C: "x86", 0xAA64: "arm64"}.get(
        machine,
        "unknown",
    )


def _sha256_file(path: Path) -> str:
    """Hash a bounded local DLL using a fixed-size streaming buffer.

    Args:
        path (Path): DLL path previously size-checked.

    Returns:
        str: Lowercase SHA-256 digest.
    """
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(DLL_HASH_CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()


def _windows_file_version(path: Path) -> str | None:
    """Read the fixed file version through the Windows version API.

    Args:
        path (Path): DLL whose version resource is queried.

    Returns:
        str | None: Four-part file version, or None without a valid resource.
    """
    if os.name != "nt":
        return None
    try:
        version_api = ctypes.WinDLL("version.dll")
        version_api.GetFileVersionInfoSizeW.argtypes = [
            ctypes.c_wchar_p,
            ctypes.POINTER(ctypes.c_uint32),
        ]
        version_api.GetFileVersionInfoSizeW.restype = ctypes.c_uint32
        version_api.GetFileVersionInfoW.argtypes = [
            ctypes.c_wchar_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_void_p,
        ]
        version_api.GetFileVersionInfoW.restype = ctypes.c_int
        version_api.VerQueryValueW.argtypes = [
            ctypes.c_void_p,
            ctypes.c_wchar_p,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(ctypes.c_uint32),
        ]
        version_api.VerQueryValueW.restype = ctypes.c_int
        ignored = ctypes.c_uint32()
        resource_size = version_api.GetFileVersionInfoSizeW(
            str(path),
            ctypes.byref(ignored),
        )
        if not 0 < resource_size <= MAX_VERSION_RESOURCE_BYTES:
            return None
        buffer = ctypes.create_string_buffer(resource_size)
        if not version_api.GetFileVersionInfoW(
            str(path),
            0,
            resource_size,
            buffer,
        ):
            return None
        value_pointer = ctypes.c_void_p()
        value_length = ctypes.c_uint32()
        if not version_api.VerQueryValueW(
            buffer,
            "\\",
            ctypes.byref(value_pointer),
            ctypes.byref(value_length),
        ):
            return None
        if value_length.value < ctypes.sizeof(_VSFixedFileInfo):
            return None
        fixed_info = ctypes.cast(
            value_pointer,
            ctypes.POINTER(_VSFixedFileInfo),
        ).contents
        if fixed_info.dwSignature != 0xFEEF04BD:
            return None
        version = fixed_info.dwFileVersionMS
        release = fixed_info.dwFileVersionLS
        return ".".join(
            (
                str(version >> 16),
                str(version & 0xFFFF),
                str(release >> 16),
                str(release & 0xFFFF),
            )
        )
    except (OSError, AttributeError, ValueError):
        return None


def _origin_for_path(path: Path) -> str:
    """Return the allowed resolver category matching an absolute path.

    Args:
        path (Path): Resolved selected DLL path.

    Returns:
        str: Origin category, or explicit local path if no category matches.
    """
    resolved = path.resolve(strict=False)
    for label, candidate in simconnect_library_candidates():
        if candidate == resolved:
            return label
    return "explicit or configured local path"


def _verified_sdk_version(sha256: str) -> str | None:
    """Return a version only for the exact hash-verified reference DLL.

    Args:
        sha256 (str): SHA-256 digest of the actual loaded DLL.

    Returns:
        str | None: SDK version known for this exact reference binary.
    """
    if sha256.casefold() == REFERENCE_SIMCONNECT_DLL_SHA256:
        return REFERENCE_SIMCONNECT_SDK_VERSION
    return None


def _configure_exports(dll: SimConnectLibraryAPI) -> None:
    """Bind documented SimConnect SDK signatures on a loaded DLL.

    Args:
        dll (SimConnectLibraryAPI): Native DLL exposing required SDK exports.

    Returns:
        None: Required exports now have explicit ctypes argument and result types.
    """
    signatures: tuple[tuple[str, list[object]], ...] = (
        (
            "SimConnect_Open",
            [
                ctypes.POINTER(ctypes.c_void_p),
                ctypes.c_char_p,
                ctypes.c_void_p,
                ctypes.c_uint32,
                ctypes.c_void_p,
                ctypes.c_uint32,
            ],
        ),
        ("SimConnect_Close", [ctypes.c_void_p]),
        (
            "SimConnect_CallDispatch",
            [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p],
        ),
        (
            "SimConnect_AddToDataDefinition",
            [
                ctypes.c_void_p,
                ctypes.c_uint32,
                ctypes.c_char_p,
                ctypes.c_char_p,
                ctypes.c_uint32,
                ctypes.c_float,
                ctypes.c_uint32,
            ],
        ),
        (
            "SimConnect_RequestDataOnSimObject",
            [ctypes.c_void_p] + [ctypes.c_uint32] * 8,
        ),
        (
            "SimConnect_GetLastSentPacketID",
            [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)],
        ),
    )
    for name, argument_types in signatures:
        function = getattr(dll, name)
        function.argtypes = argument_types
        function.restype = ctypes.c_long
