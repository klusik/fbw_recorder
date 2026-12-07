# Project: FBW Recorder
# Repository: https://github.com/klusik/fbw_recorder
# File: src/fbw_recorder/infrastructure/settings.py
# Module Type: Local configuration
# Purpose: Manage private, validated recorder preferences.
# Responsibilities: Resolve per-user data paths and atomically save settings.
# Author: Rudolf Klusal
# License: GPL-3.0-only

import json
import os
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path, PureWindowsPath


DEFAULT_SOURCES = (
    "simconnect", "aircraft", "fdr", "coherent", "simbridge", "performance",
    "windows",
)
SETTINGS_FILE = "settings.json"
DEFAULT_HOTKEY = "Ctrl+Shift+F9"

# Type: int. Units: bytes. Scope: one per-user profile.
# Consumers: recorder storage admission. Rationale: budget for several hours
# of sampled flight and a bounded FDR cache on a typical system drive.
DEFAULT_DISK_BUDGET = 2 * 1024**3

# Type: int. Units: bytes. Scope: one settings file.
# Consumers: settings reader and writer. Rationale: fit manually configured
# local roots and reject unexpectedly large files before decoding.
MAX_SETTINGS_BYTES = 64 * 1024

# Type: int. Units: bytes. Scope: supported recorder preferences.
# Consumers: settings validation. Rationale: keep space for metadata, WAL,
# a retained incident and a useful working set even on a constrained drive.
MIN_DISK_BUDGET = 64 * 1024**2

# Type: int. Units: seconds. Scope: a newly marked incident.
# Consumers: engine pinning and settings validation. Rationale: protect
# half an hour of lead-up and five minutes of ongoing recording by default.
DEFAULT_PRE_SECONDS = 30 * 60
DEFAULT_POST_SECONDS = 5 * 60

# Type: int. Units: seconds. Scope: configurable per-incident window side.
# Consumers: settings validation. Rationale: cap the working set pinned by
# accidentally oversized consent while permitting extended investigations.
MAX_WINDOW_SECONDS = 24 * 60 * 60


@dataclass(frozen=True, slots=True)
class RecorderSettings:
    """Store private preferences and explicit optional source consent."""

    enabled_sources: tuple[str, ...] = DEFAULT_SOURCES
    work_directories: tuple[Path, ...] = ()
    simbridge_directory: Path | None = None
    converter_directory: Path | None = None
    simconnect_library: Path | None = None
    coherent_enabled: bool = False
    disk_budget_bytes: int = DEFAULT_DISK_BUDGET
    pre_seconds: int = DEFAULT_PRE_SECONDS
    post_seconds: int = DEFAULT_POST_SECONDS
    hotkey: str = DEFAULT_HOTKEY


class SettingsError(RuntimeError):
    """Indicate that the profile preferences failed to validate or save."""


def default_data_directory() -> Path:
    """Resolve the recorder's private user-data root on this platform.

    Returns:
        Path: Local AppData on Windows or the XDG user data location on Linux.
    """
    if os.name == "nt":
        profile_root = Path(os.environ.get(
            "LOCALAPPDATA", str(Path.home() / "AppData" / "Local")
        ))
        return profile_root / "FBW Recorder"
    profile_root = Path(os.environ.get(
        "XDG_DATA_HOME", str(Path.home() / ".local" / "share")
    ))
    return profile_root / "fbw-recorder"


def _local_path(value: object, name: str) -> Path | None:
    """Validate a local configured path without inspecting its target.

    Args:
        value (object): Optional JSON string from the preferences.
        name (str): Preference field to identify in a validation error.

    Returns:
        Path | None: Absolute local path or None for automatic discovery.
    """
    if value is None:
        return None
    if isinstance(value, str) and "\x00" not in value:
        path = Path(value)
        windows_path = PureWindowsPath(value)
        if path.is_absolute() and not windows_path.drive.startswith("\\"):
            return path
    raise SettingsError(f"{name} must be an absolute local path.")


def _parse_settings(data: object) -> RecorderSettings:
    """Build the current preferences from a validated JSON object.

    Args:
        data (object): Decoded preferences with optional supported fields.

    Returns:
        RecorderSettings: Valid persisted choices with defaults for omissions.
    """
    if not isinstance(data, dict):
        raise SettingsError("Settings must contain a JSON object.")
    defaults = RecorderSettings()
    sources = data.get("enabled_sources", list(defaults.enabled_sources))
    if not isinstance(sources, list) or not all(
        isinstance(source, str) and source in DEFAULT_SOURCES for source in sources
    ):
        raise SettingsError("Settings refer to an unknown diagnostic source.")
    work_roots = data.get("work_directories", [])
    if not isinstance(work_roots, list):
        raise SettingsError("Aircraft work locations must be listed as paths.")
    paths = tuple(_local_path(root, "Work location") for root in work_roots)
    allow_coherent = data.get("coherent_enabled", defaults.coherent_enabled)
    budget = data.get("disk_budget_bytes", defaults.disk_budget_bytes)
    pre_seconds = data.get("pre_seconds", defaults.pre_seconds)
    post_seconds = data.get("post_seconds", defaults.post_seconds)
    hotkey = data.get("hotkey", defaults.hotkey)
    if type(allow_coherent) is not bool:
        raise SettingsError("Coherent access requires an explicit on/off choice.")
    if type(budget) is not int or budget < MIN_DISK_BUDGET:
        raise SettingsError("Recorder disk capacity must be at least 64 MiB.")
    if any(
        type(window) is not int or not 0 <= window <= MAX_WINDOW_SECONDS
        for window in (pre_seconds, post_seconds)
    ):
        raise SettingsError("Incident windows must be between zero and 24 hours.")
    if not isinstance(hotkey, str) or not hotkey.strip() or len(hotkey) > 80:
        raise SettingsError("Choose a valid incident shortcut.")
    return RecorderSettings(
        enabled_sources=tuple(dict.fromkeys(sources)),
        work_directories=tuple(dict.fromkeys(path for path in paths if path)),
        simbridge_directory=_local_path(
            data.get("simbridge_directory"), "SimBridge location"
        ),
        converter_directory=_local_path(
            data.get("converter_directory"), "FDR converter location"
        ),
        simconnect_library=_local_path(
            data.get("simconnect_library"), "SimConnect library"
        ),
        coherent_enabled=allow_coherent,
        disk_budget_bytes=budget,
        pre_seconds=pre_seconds,
        post_seconds=post_seconds,
        hotkey=hotkey,
    )


def load_settings(data_directory: Path) -> RecorderSettings:
    """Read settings while preserving an invalid profile for inspection.

    Args:
        data_directory (Path): Recorder's private data directory.

    Returns:
        RecorderSettings: The existing profile, or defaults on first launch.
    """
    try:
        with (data_directory / SETTINGS_FILE).open("rb") as stream:
            content = stream.read(MAX_SETTINGS_BYTES + 1)
    except FileNotFoundError:
        return RecorderSettings()
    except OSError as error:
        raise SettingsError("Unable to read recorder settings.") from error
    if len(content) > MAX_SETTINGS_BYTES:
        raise SettingsError("Recorder settings exceed their supported size.")
    try:
        data = json.loads(content)
    except (UnicodeError, ValueError) as error:
        raise SettingsError("Recorder settings contain invalid JSON.") from error
    return _parse_settings(data)


def save_settings(data_directory: Path, settings: RecorderSettings) -> None:
    """Replace the profile only after validating and flushing the new copy.

    Args:
        data_directory (Path): Recorder's private data directory.
        settings (RecorderSettings): Explicit preferences to persist.

    Returns:
        None: The complete validated profile is stored.
    """
    values = asdict(settings)
    values["enabled_sources"] = list(settings.enabled_sources)
    values["work_directories"] = [str(path) for path in settings.work_directories]
    for key in ("simbridge_directory", "converter_directory", "simconnect_library"):
        value = values[key]
        values[key] = str(value) if value is not None else None
    _parse_settings(values)
    content = (json.dumps(values, indent=2) + "\n").encode()
    if len(content) > MAX_SETTINGS_BYTES:
        raise SettingsError("Recorder settings exceed their supported size.")
    temporary: Path | None = None
    try:
        data_directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        with tempfile.NamedTemporaryFile(
            mode="wb", prefix=".settings-", dir=data_directory, delete=False
        ) as stream:
            temporary = Path(stream.name)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(data_directory / SETTINGS_FILE)
    except OSError as error:
        raise SettingsError("Unable to save recorder settings.") from error
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
