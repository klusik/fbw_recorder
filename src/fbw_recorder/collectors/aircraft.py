# Project: FBW Recorder
# Repository: https://github.com/klusik/fbw_recorder
# File: src/fbw_recorder/collectors/aircraft.py
# Module Type: Collector
# Purpose: Discover installed FBW aircraft package metadata.
# Responsibilities: Inspect configured MSFS package roots without assuming use.
# Author: Rudolf Klusal
# License: GPL-3.0-only
"""Discover A32NX and A380X package metadata from user-selected roots."""

import json
from itertools import islice
import os
from pathlib import Path
import time

from fbw_recorder.models.records import (
    CollectorReport,
    CollectorState,
    Observation,
)

# Purpose: Bound manifest bytes read from any discovered package.
# Type: int. Units: bytes. Scope: one aircraft package manifest.
# Consumers: AircraftCollector.poll. Rationale: Ignore unexpectedly large files.
MAX_MANIFEST_BYTES = 262144
# Purpose: Limit direct package-directory candidates checked per root.
# Type: int. Units: directories. Scope: one aircraft collector poll.
# Consumers: AircraftCollector._candidate_directories. Rationale: Bound scans.
MAX_PACKAGE_CANDIDATES = 1000
# Purpose: Refresh installed aircraft metadata at a background rate.
# Type: float. Units: seconds. Scope: one aircraft collector.
# Consumers: AircraftCollector.poll. Rationale: Manifests rarely change in flight.
PACKAGE_SCAN_INTERVAL_SECONDS = 60.0


def discover_msfs_package_roots() -> tuple[Path, ...]:
    """Return known MSFS 2024 Windows package roots when their folders exist.

    Returns:
        tuple[Path, ...]: Existing Store and Steam package roots.
    """
    local_app_data = os.environ.get("LOCALAPPDATA", "")
    roaming_app_data = os.environ.get("APPDATA", "")
    candidates: list[Path] = []
    if local_app_data:
        candidates.append(
            Path(local_app_data)
            / "Packages"
            / "Microsoft.Limitless_8wekyb3d8bbwe"
            / "LocalCache"
            / "Packages"
        )
    if roaming_app_data:
        candidates.append(
            Path(roaming_app_data)
            / "Microsoft Flight Simulator 2024"
            / "Packages"
        )
    return tuple(path for path in candidates if path.is_dir())


class AircraftCollector:
    """Find known FBW package manifests under configured simulator roots."""

    source = "aircraft"

    def __init__(self, roots: tuple[Path, ...]) -> None:
        """Store the configured package roots.

        Args:
            roots (tuple[Path, ...]): User-selected MSFS package or work roots.

        Returns:
            None: Stores roots for bounded scans.
        """
        self._roots = roots
        self._last_scan = 0.0
        self._fingerprints: dict[str, tuple[str, str, str, str]] = {}
        self._last_state = CollectorState.UNAVAILABLE
        self._last_detail = "Aircraft package metadata has not been scanned."

    def poll(self) -> CollectorReport:
        """Report matching package manifests as installed, not active.

        Returns:
            CollectorReport: Discovered package metadata or an absence report.
        """
        now = time.monotonic()
        if now - self._last_scan < PACKAGE_SCAN_INTERVAL_SECONDS:
            return CollectorReport(
                self.source,
                self._last_state,
                self._last_detail,
            )
        self._last_scan = now
        observations: list[Observation] = []
        current_fingerprints: dict[str, tuple[str, str, str, str]] = {}
        visited: set[Path] = set()
        for root in self._roots:
            for package in self._candidate_directories(root):
                resolved = package.resolve()
                if resolved in visited:
                    continue
                visited.add(resolved)
                manifest = package / "manifest.json"
                try:
                    if manifest.stat().st_size > MAX_MANIFEST_BYTES:
                        continue
                    data = json.loads(manifest.read_text(encoding="utf-8"))
                    manifest_key = str(manifest.resolve())
                except (OSError, RuntimeError, UnicodeError, json.JSONDecodeError):
                    continue
                title = str(data.get("title", ""))
                package_name = str(data.get("package_name", ""))
                identity = f"{title} {package_name}".casefold()
                fbw_a380 = "a380x" in identity or (
                    "flybywire" in identity and "a380" in identity
                )
                fbw_a32 = "a32nx" in identity or (
                    "flybywire" in identity and "a320" in identity
                )
                if not (fbw_a32 or fbw_a380):
                    continue
                aircraft = "A380X" if fbw_a380 else "A32NX"
                version = str(data.get("package_version", ""))[:100]
                fingerprint = (aircraft, title[:200], package_name[:200], version)
                current_fingerprints[manifest_key] = fingerprint
                if self._fingerprints.get(manifest_key) == fingerprint:
                    continue
                observations.append(
                    Observation(
                        self.source,
                        "installed_package",
                        {
                            "aircraft": aircraft,
                            "title": title[:200],
                            "package_name": package_name[:200],
                            "version": version,
                            "package_folder": package.name[:255],
                            "active_aircraft": False,
                        },
                        observed_monotonic_ns=time.monotonic_ns(),
                    )
                )
        detail = (
            "Installed package metadata found; active use is not inferred."
            if current_fingerprints
            else "No recognized package manifest found under configured roots."
        )
        self._fingerprints = current_fingerprints
        self._last_state = (
            CollectorState.RECORDING if current_fingerprints else CollectorState.UNAVAILABLE
        )
        self._last_detail = detail
        return CollectorReport(
            self.source,
            self._last_state,
            detail,
            tuple(observations),
        )

    def _candidate_directories(self, root: Path) -> tuple[Path, ...]:
        """Return package dirs likely to contain an FBW manifest.

        Args:
            root (Path): Configured package, work, or community root.

        Returns:
            tuple[Path, ...]: Existing package candidate directories.
        """
        candidates: list[Path] = [root]
        for child_name in ("Community", "Official", "Packages", "work"):
            candidates.append(root / child_name)
        output: list[Path] = []
        for parent in candidates:
            try:
                children = tuple(
                    islice(parent.iterdir(), MAX_PACKAGE_CANDIDATES)
                )
            except OSError:
                continue
            for child in children:
                folded = child.name.casefold()
                if child.is_dir() and (
                    "a32nx" in folded
                    or "a380x" in folded
                    or ("flybywire" in folded and ("a320" in folded or "a380" in folded))
                ):
                    output.append(child)
        if root.is_dir():
            output.append(root)
        return tuple(output)

    def close(self) -> None:
        """Perform no cleanup because discovery holds no open resources.

        Returns:
            None: No resource remains open between polls.
        """
        return None
