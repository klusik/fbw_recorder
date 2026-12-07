# Project: FBW Recorder
# Repository: https://github.com/klusik/fbw_recorder
# File: src/fbw_recorder/collectors/fdr.py
# Module Type: Collector
# Purpose: Preserve bounded copies of completed simulator FDR files.
# Responsibilities: Copy stable source files into the recorder artifact cache.
# Author: Rudolf Klusal
# License: GPL-3.0-only
"""Copy closed FDR recordings into the recorder-owned artifact cache."""

from datetime import datetime, timezone
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import shutil
import time
from typing import Protocol

from fbw_recorder.models.records import (
    CollectorReport,
    CollectorState,
    Observation,
)

# Purpose: Bound an individual FDR artifact copied by this collector.
# Type: int. Units: bytes. Scope: one FDR artifact.
# Consumers: FdrArtifactCollector.poll. Rationale: Avoid uncontrolled disk use.
MAX_FDR_ARTIFACT_BYTES = 536870912
# Purpose: Limit FDR bytes read in any single worker poll.
# Type: int. Units: bytes. Scope: one poll of the FDR collector.
# Consumers: FdrArtifactCollector.poll. Rationale: Continue large copies incrementally.
MAX_FDR_COPY_BYTES_PER_POLL = 16777216
# Purpose: Require an unchanged source before copying it.
# Type: float. Units: seconds. Scope: one source FDR file.
# Consumers: FdrArtifactCollector.poll. Rationale: Avoid copying an active log.
FDR_STABLE_AGE_SECONDS = 30.0
# Purpose: Reserve storage for SQLite, settings, and other recorder artifacts.
# Type: float. Units: disk-budget fraction. Scope: FDR artifact cache.
# Consumers: FdrArtifactCollector.poll. Rationale: FDR copies cannot consume all storage.
FDR_ARTIFACT_BUDGET_FRACTION = 0.75
# Purpose: Limit filesystem traversal work per source root.
# Type: int. Units: directories. Scope: one FDR discovery scan.
# Consumers: FdrArtifactCollector._iter_fdr_files. Rationale: Bound broad roots.
MAX_FDR_SCAN_DIRECTORIES = 2000
# Purpose: Limit the number of FDR paths retained from one discovery scan.
# Type: int. Units: files. Scope: one complete FDR path scan.
# Consumers: FdrArtifactCollector._iter_fdr_files. Rationale: Bound candidate state.
MAX_FDR_FILES_PER_SCAN = 1000
# Purpose: Bound remembered rejected source identities.
# Type: int. Units: source files. Scope: one collector lifetime.
# Consumers: FdrArtifactCollector.poll. Rationale: Avoid retrying unchanged omissions.
MAX_FDR_REJECTIONS = 2000
# Purpose: Refresh candidate discovery at a bounded interval.
# Type: float. Units: seconds. Scope: FDR collector.
# Consumers: FdrArtifactCollector.poll. Rationale: Avoid full scans on each worker tick.
FDR_SCAN_INTERVAL_SECONDS = 30.0


class DigestContext(Protocol):
    """Describe the incremental hash operations used for verified copies."""

    def update(self, data: bytes) -> None:
        """Add bytes to the running digest.

        Args:
            data (bytes): Newly copied data.

        Returns:
            None: Extends the running digest.
        """
        ...

    def hexdigest(self) -> str:
        """Return the final lowercase hexadecimal digest.

        Returns:
            str: SHA-256 digest of all copied bytes.
        """
        ...


@dataclass
class PendingCopy:
    """Track one bounded, resumable FDR copy."""

    temporary_path: Path
    copied_bytes: int
    digest: DigestContext


def discover_fbw_work_directories() -> tuple[Path, ...]:
    """Find exact known FBW aircraft work paths for Store and Steam installs.

    Returns:
        tuple[Path, ...]: Existing A32NX and A380X work directories.
    """
    local_app_data = os.environ.get("LOCALAPPDATA", "")
    roaming_app_data = os.environ.get("APPDATA", "")
    roots: list[Path] = []
    if local_app_data:
        local = Path(local_app_data)
        roots.extend(
            (
                local
                / "Packages"
                / "Microsoft.Limitless_8wekyb3d8bbwe"
                / "LocalState"
                / "packages",
                local
                / "Packages"
                / "Microsoft.FlightSimulator_8wekyb3d8bbwe"
                / "LocalState"
                / "packages",
            )
        )
    if roaming_app_data:
        roaming = Path(roaming_app_data)
        roots.extend(
            (
                roaming / "Microsoft Flight Simulator 2024" / "Packages",
                roaming / "Microsoft Flight Simulator" / "Packages",
            )
        )
    package_names = (
        "flybywire-aircraft-a320-neo",
        "flybywire-aircraft-a380-842",
    )
    candidates = tuple(
        root / package_name / "work"
        for root in roots
        for package_name in package_names
    )
    return tuple(path for path in candidates if path.is_dir())


class FdrArtifactCollector:
    """Preserve unchanged FDR files found under configured work roots."""

    source = "fdr"

    def __init__(
        self,
        roots: tuple[Path, ...],
        artifact_directory: Path,
        disk_budget_bytes: int,
    ) -> None:
        """Initialize configured source and artifact locations.

        Args:
            roots (tuple[Path, ...]): User-selected MSFS package/work roots.
            artifact_directory (Path): Recorder-owned artifact cache directory.
            disk_budget_bytes (int): Maximum aggregate artifact cache size.

        Returns:
            None: Stores the locations and budget.
        """
        self._roots = roots
        self._artifact_directory = artifact_directory
        self._disk_budget_bytes = disk_budget_bytes
        self._seen: set[tuple[str, int, int]] = set()
        self._rejected: set[tuple[str, int, int]] = set()
        self._pending: dict[tuple[str, int, int], PendingCopy] = {}
        self._candidate_paths: tuple[Path, ...] = ()
        self._last_scan = 0.0

    def poll(self) -> CollectorReport:
        """Copy eligible FDR files and report their recorder-relative paths.

        Returns:
            CollectorReport: Copied artifacts and explicit bounded omissions.
        """
        observations: list[Observation] = []
        dropped = 0
        now = time.monotonic()
        if now - self._last_scan >= FDR_SCAN_INTERVAL_SECONDS:
            self._candidate_paths = tuple(
                path
                for root in self._roots
                for path in self._iter_fdr_files(root)
            )
            self._last_scan = now
        remaining_copy_bytes = MAX_FDR_COPY_BYTES_PER_POLL
        for source_path in self._candidate_paths:
            if remaining_copy_bytes <= 0:
                break
            try:
                status = source_path.stat()
                key = (str(source_path.resolve()), status.st_size, status.st_mtime_ns)
                if key in self._seen or key in self._rejected:
                    continue
                if status.st_size > MAX_FDR_ARTIFACT_BYTES:
                    dropped += 1
                    self._remember_rejection(key)
                    continue
                if time.time() - status.st_mtime < FDR_STABLE_AGE_SECONDS:
                    continue
                self._artifact_directory.mkdir(parents=True, exist_ok=True)
                key_digest = hashlib.sha256(key[0].encode("utf-8")).hexdigest()[:24]
                partial_path = self._artifact_directory / f".{key_digest}.partial"
                for stale_key, stale_progress in tuple(self._pending.items()):
                    if stale_key[0] == key[0] and stale_key != key:
                        self._discard_pending(stale_key, stale_progress)
                used = sum(
                    item.stat().st_size
                    for item in self._artifact_directory.iterdir()
                    if item.is_file() and item != partial_path
                )
                if used + status.st_size > int(
                    self._disk_budget_bytes * FDR_ARTIFACT_BUDGET_FRACTION
                ):
                    dropped += 1
                    self._remember_rejection(key)
                    continue
                progress = self._pending.get(key)
                if progress is None:
                    progress = PendingCopy(
                        partial_path,
                        0,
                        hashlib.sha256(),
                    )
                    self._pending[key] = progress
                copied_bytes, source_valid = self._copy_chunk(
                    source_path,
                    status.st_size,
                    progress,
                    remaining_copy_bytes,
                )
                remaining_copy_bytes -= copied_bytes
                if not source_valid:
                    dropped += 1
                    self._discard_pending(key, progress)
                    self._remember_rejection(key)
                    continue
                if progress.copied_bytes < status.st_size:
                    continue
                after = source_path.stat()
                if (after.st_size, after.st_mtime_ns) != (status.st_size, status.st_mtime_ns):
                    dropped += 1
                    self._discard_pending(key, progress)
                    continue
                digest = progress.digest.hexdigest()
                relative = Path("artifacts") / "fdr" / f"{digest}.fdr"
                final_path = self._artifact_directory / f"{digest}.fdr"
                if not final_path.exists():
                    shutil.move(str(progress.temporary_path), str(final_path))
                self._pending.pop(key, None)
                self._seen.add(key)
                observations.append(
                    Observation(
                        self.source,
                        "fdr_artifact",
                        {
                            "artifact": relative.as_posix(),
                            "source_name": source_path.name[:255],
                            "size_bytes": status.st_size,
                            "sha256": digest,
                        },
                        observed_utc=datetime.now(timezone.utc).isoformat(),
                        observed_monotonic_ns=time.monotonic_ns(),
                    )
                )
            except OSError:
                dropped += 1
        has_work_root = any(root.is_dir() for root in self._roots)
        return CollectorReport(
            self.source,
            CollectorState.RECORDING if has_work_root else CollectorState.UNAVAILABLE,
            (
                "Monitoring configured work folders for stable FDR artifacts."
                if has_work_root
                else "No configured or discovered FBW work folder is available."
            ),
            tuple(observations),
            dropped,
        )

    def _iter_fdr_files(self, root: Path) -> tuple[Path, ...]:
        """Find FDR files beneath one configured root without following links.

        Args:
            root (Path): Search root selected by the user.

        Returns:
            tuple[Path, ...]: At most the configured candidate cap.
        """
        found: list[Path] = []
        visited_directories = 0
        try:
            for directory, subdirectories, filenames in os.walk(
                root,
                followlinks=False,
            ):
                visited_directories += 1
                if visited_directories > MAX_FDR_SCAN_DIRECTORIES:
                    break
                subdirectories[:] = [
                    name for name in subdirectories
                    if not (Path(directory) / name).is_symlink()
                ]
                for filename in filenames:
                    if filename.casefold().endswith(".fdr"):
                        found.append(Path(directory) / filename)
                        if len(found) >= MAX_FDR_FILES_PER_SCAN:
                            return tuple(found)
        except OSError:
            return tuple(found)
        return tuple(found)

    def _copy_chunk(
        self,
        source: Path,
        expected_size: int,
        progress: PendingCopy,
        byte_budget: int,
    ) -> tuple[int, bool]:
        """Copy one bounded chunk into an in-progress artifact.

        Args:
            source (Path): Source FDR recording.
            expected_size (int): Size observed before the copy.
            progress (PendingCopy): Incremental copy state.
            byte_budget (int): Remaining copy allowance this poll.

        Returns:
            tuple[int, bool]: Bytes copied and whether the source remains stable.
        """
        try:
            with source.open("rb") as source_stream, progress.temporary_path.open("ab") as target:
                source_stream.seek(progress.copied_bytes)
                remaining = min(
                    expected_size - progress.copied_bytes,
                    byte_budget,
                )
                copied = 0
                while remaining > 0:
                    chunk = source_stream.read(min(1024 * 1024, remaining))
                    if not chunk:
                        break
                    progress.digest.update(chunk)
                    target.write(chunk)
                    progress.copied_bytes += len(chunk)
                    remaining -= len(chunk)
                    copied += len(chunk)
            current = source.stat()
            return copied, current.st_size == expected_size
        except OSError:
            return 0, False

    def _discard_pending(
        self,
        key: tuple[str, int, int],
        progress: PendingCopy,
    ) -> None:
        """Remove a failed partial copy and forget its state.

        Args:
            key (tuple[str, int, int]): Source path, size, and mtime identity.
            progress (PendingCopy): Partial-copy state to discard.

        Returns:
            None: Removes the partial file if possible.
        """
        self._pending.pop(key, None)
        progress.temporary_path.unlink(missing_ok=True)

    def _remember_rejection(self, key: tuple[str, int, int]) -> None:
        """Remember an unchanged omitted file within a bounded key cache.

        Args:
            key (tuple[str, int, int]): Source path, size, and mtime identity.

        Returns:
            None: Prevents repeated omission counts for the same file version.
        """
        if len(self._rejected) >= MAX_FDR_REJECTIONS:
            self._rejected.pop()
        self._rejected.add(key)

    def close(self) -> None:
        """Drop the in-memory duplicate index.

        Returns:
            None: No file handles remain open.
        """
        self._seen.clear()
        self._rejected.clear()
        for key, progress in tuple(self._pending.items()):
            self._discard_pending(key, progress)
        self._candidate_paths = ()
