# Project: FBW Recorder
# Repository: https://github.com/klusik/fbw_recorder
# File: src/fbw_recorder/collectors/simbridge.py
# Module Type: Collector
# Purpose: Discover and tail local FlyByWire SimBridge logs.
# Responsibilities: Read bounded log tails and notice rotation safely.
# Author: Rudolf Klusal
# License: GPL-3.0-only
"""Read text log tails from known SimBridge locations."""

from datetime import datetime, timezone
import os
from pathlib import Path
import time

import psutil

from fbw_recorder.models.records import (
    CollectorReport,
    CollectorState,
    Observation,
)

# Purpose: Bound text read from a SimBridge log in one poll.
# Type: int. Units: bytes. Scope: one collector poll.
# Consumers: SimBridgeCollector.poll. Rationale: Keep log reads responsive.
MAX_LOG_TAIL_BYTES = 65536
# Purpose: Bound the number of files inspected per poll.
# Type: int. Units: files. Scope: one collector poll.
# Consumers: SimBridgeCollector.poll. Rationale: Limit directory enumeration.
MAX_LOG_FILES = 32


class SimBridgeCollector:
    """Tail FBW SimBridge rotating text logs from a configured path."""

    source = "simbridge"

    def __init__(self, directory: Path | None) -> None:
        """Store the optional configured SimBridge directory.

        Args:
            directory (Path | None): User-selected installation path.

        Returns:
            None: Initializes file offsets.
        """
        self._directory = directory or self._discover_directory()
        self._positions: dict[Path, tuple[int, int]] = {}

    def _discover_directory(self) -> Path | None:
        """Find the documented user-data path used by SimBridge.

        Returns:
            Path | None: Existing Documents or AppData SimBridge directory.
        """
        documents = Path.home() / "Documents" / "FlyByWireSim" / "Simbridge"
        app_data = os.environ.get("APPDATA", "")
        one_drive = os.environ.get("OneDrive", "")
        candidates = [documents]
        if one_drive:
            candidates.append(
                Path(one_drive)
                / "Documents"
                / "FlyByWireSim"
                / "Simbridge"
            )
        if app_data:
            candidates.append(
                Path(app_data) / "FlyByWireSim" / "Simbridge"
            )
        return next((path for path in candidates if path.is_dir()), None)

    def poll(self) -> CollectorReport:
        """Return process discovery and newly appended log text.

        Returns:
            CollectorReport: Current process and log-tail observations.
        """
        logs = self._find_logs()
        observations: list[Observation] = []
        process_names: list[str] = []
        for process in psutil.process_iter(["pid", "name", "exe"]):
            name = process.info.get("name") or ""
            if "simbridge" in name.casefold():
                process_names.append(name[:200])
        observations.append(
            Observation(
                self.source,
                "simbridge_status",
                {
                    "running": bool(process_names),
                    "process_names": process_names[:10],
                    "log_directory_found": bool(logs),
                },
                observed_utc=datetime.now(timezone.utc).isoformat(),
                observed_monotonic_ns=time.monotonic_ns(),
            )
        )
        for path in logs[:MAX_LOG_FILES]:
            text = self._read_new_text(path)
            if text:
                observations.append(
                    Observation(
                        self.source,
                        "simbridge_log_tail",
                        {"file": path.name[:255], "text": text},
                        observed_utc=datetime.now(timezone.utc).isoformat(),
                        observed_monotonic_ns=time.monotonic_ns(),
                    )
                )
        return CollectorReport(
            self.source,
            CollectorState.RECORDING if logs or process_names else CollectorState.UNAVAILABLE,
            "Read-only SimBridge process and rotating log discovery.",
            tuple(observations),
        )

    def _find_logs(self) -> tuple[Path, ...]:
        """Find supported SimBridge log names under known resources paths.

        Returns:
            tuple[Path, ...]: Existing recent log files.
        """
        if self._directory is None:
            return ()
        roots = (
            self._directory / "resources" / "logs",
            self._directory / "logs",
        )
        paths: list[Path] = []
        for root in roots:
            try:
                for path in root.glob("fbw-simbridge-*.log"):
                    if path.is_file() and not path.is_symlink():
                        paths.append(path)
                        if len(paths) >= MAX_LOG_FILES:
                            return tuple(sorted(paths, key=lambda item: item.stat().st_mtime))
            except OSError:
                continue
        return tuple(sorted(paths, key=lambda item: item.stat().st_mtime))

    def _read_new_text(self, path: Path) -> str:
        """Read at most the newest bounded bytes after rotation detection.

        Args:
            path (Path): Candidate log path.

        Returns:
            str: UTF-8 replacement-decoded appended text, if any.
        """
        try:
            status = path.stat()
            identity = (status.st_ino, status.st_size)
            previous = self._positions.get(path)
            offset = 0 if previous is None or status.st_size < previous[1] else previous[1]
            if previous is not None and status.st_ino != previous[0]:
                offset = 0
            if status.st_size - offset > MAX_LOG_TAIL_BYTES:
                offset = status.st_size - MAX_LOG_TAIL_BYTES
            with path.open("rb") as stream:
                stream.seek(offset)
                content = stream.read(MAX_LOG_TAIL_BYTES)
            self._positions[path] = identity
            return content.decode("utf-8", errors="replace")
        except OSError:
            self._positions.pop(path, None)
            return ""

    def close(self) -> None:
        """Forget file cursors without retaining open files.

        Returns:
            None: No file handles remain open.
        """
        self._positions.clear()
