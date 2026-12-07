# Project: FBW Recorder
# Repository: https://github.com/klusik/fbw_recorder
# File: src/fbw_recorder/repositories/storage.py
# Module Type: Repository
# Purpose: Persist recorder sessions, events, and incidents in SQLite.
# Responsibilities: Durable event writes, retention, recovery, and snapshots.
# Author: Rudolf Klusal
# License: GPL-3.0-only

"""SQLite persistence for recorder telemetry and incident metadata."""

import json
import os
import sqlite3
import threading
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterator

from fbw_recorder.infrastructure.redaction import sanitize_diagnostic_payload
from fbw_recorder.models.records import JsonObject, Observation

SCHEMA_VERSION = 2
"""Type: int; Units: schema version; Scope: storage; Consumers: migrations; Rationale: explicit format evolution."""

# Type: float. Units: disk-budget fraction. Scope: SQLite database and WAL.
# Consumers: worker storage and FDR artifact allocation. Rationale: leave
# 75% for the FDR cache and reserve the remaining 5% for profile overhead.
DATABASE_BUDGET_FRACTION = 0.20
# Type: float. Units: database-budget fraction. Scope: SQLite WAL.
# Consumers: checkpoint and admission policy. Rationale: cap pinned-reader WAL growth.
WAL_BUDGET_FRACTION = 0.05
# Type: int. Units: bytes. Scope: one event payload.
# Consumers: event admission and IPC pages. Rationale: bound indivisible writes.
MAX_OBSERVATION_BYTES = 16 * 1024
# Type: int. Units: seconds. Scope: detailed history.
# Consumers: event retention. Rationale: keep the requested pre-incident window.
DETAIL_RETENTION_SECONDS = 30 * 60
# Type: int. Units: seconds. Scope: sparse history.
# Consumers: history retention. Rationale: preserve several-hour trend context.
SPARSE_HISTORY_SECONDS = 6 * 60 * 60
# Type: int. Units: seconds. Scope: sparse performance history.
# Consumers: downsampled history rows. Rationale: bound long-flight growth.
SPARSE_HISTORY_INTERVAL_SECONDS = 60
# Type: int. Units: rows. Scope: one incident snapshot.
# Consumers: archive readers. Rationale: bound stream work and archive size.
MAX_SNAPSHOT_EVENTS = 100_000
# Type: int. Units: bytes. Scope: one incident snapshot.
# Consumers: archive readers. Rationale: bound event stream payload size.
MAX_SNAPSHOT_BYTES = 256 * 1024 * 1024
# Type: int. Units: pages. Scope: one retention pass.
# Consumers: SQLite incremental vacuum. Rationale: bound maintenance latency.
VACUUM_PAGE_BATCH = 128
# Type: int. Units: rows. Scope: one size-pressure pass.
# Consumers: oldest-first event eviction. Rationale: bound lock duration.
EVICTION_BATCH_ROWS = 64
# Type: int. Units: passes. Scope: one event admission.
# Consumers: quota relief. Rationale: cap synchronous cleanup work.
MAX_EVICTION_PASSES = 8
# Type: int. Units: bytes. Scope: each SQLite database allocation.
# Consumers: status and admission. Rationale: reserve space for WAL and controls.
MINIMUM_CONTROL_RESERVE_BYTES = 256 * 1024
# Type: int. Units: bytes. Scope: one database admission.
# Consumers: capacity guard. Rationale: cover a single row and index growth.
ADMISSION_RESERVE_BYTES = 512 * 1024
# Type: int. Units: nanoseconds. Scope: periodic retention.
# Consumers: event writer. Rationale: avoid pruning on every sample.
RETENTION_CHECK_INTERVAL_NS = 60 * 1_000_000_000
# Type: int. Units: nanoseconds. Scope: sparse history buckets.
# Consumers: history table. Rationale: sample long-term trends once per minute.
SPARSE_HISTORY_INTERVAL_NS = SPARSE_HISTORY_INTERVAL_SECONDS * 1_000_000_000
TEXT_DIAGNOSTIC_SOURCES = frozenset({"simbridge", "windows", "coherent"})
# Type: int. Units: event rows. Scope: one IPC page.
# Consumers: event command. Rationale: bound decoded page memory.
MAX_EVENT_PAGE = 20


class StorageCapacityError(RuntimeError):
    """Indicate bounded storage cannot admit more observations safely."""

    def __init__(self, message: str, *, exhausted: bool = True) -> None:
        """Create a capacity error and record whether storage is exhausted.

        Args:
            message (str): Human-readable capacity failure reason.
            exhausted (bool): Whether the shared storage quota is exhausted.

        Returns:
            None: The failure classification is stored on the exception.
        """
        super().__init__(message)
        self.exhausted = exhausted


class StorageUnavailableError(RuntimeError):
    """Indicate SQLite is locked or the filesystem rejected a write."""


class SnapshotLimitError(RuntimeError):
    """Indicate an incident snapshot exceeds the supported stream bound."""


class RecordingStorage:
    """Own the writable SQLite database and its active session."""

    def __init__(
        self, data_directory: Path, disk_budget_bytes: int,
        monotonic_clock: Callable[[], int] = time.monotonic_ns,
        retention_seconds: int = DETAIL_RETENTION_SECONDS,
    ) -> None:
        """Open or recover storage.

        Args:
            data_directory (Path): Root directory for recorder data.
            disk_budget_bytes (int): Configured maximum storage allocation.
            monotonic_clock (Callable[[], int]): Monotonic nanosecond clock.
            retention_seconds (int): Detailed pre-incident ring retention window.

        Returns:
            None: Initializes the database and creates a session on demand.
        """
        self.data_directory = data_directory
        self.disk_budget_bytes = disk_budget_bytes
        self.database_budget_bytes = int(
            disk_budget_bytes * DATABASE_BUDGET_FRACTION
        )
        self.retention_seconds = max(DETAIL_RETENTION_SECONDS, retention_seconds)
        self.wal_budget_bytes = max(
            1024 * 1024,
            int(self.database_budget_bytes * WAL_BUDGET_FRACTION),
        )
        self.database_page_limit_bytes = max(
            1024 * 1024,
            self.database_budget_bytes - self.wal_budget_bytes - 256 * 1024,
        )
        self.monotonic_clock = monotonic_clock
        self.database_path = data_directory / "recorder.sqlite3"
        self.loss_ledger_path = data_directory / "storage.losses.json"
        self._lock = threading.RLock()
        data_directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        is_new_database = (
            not self.database_path.exists() or self.database_path.stat().st_size == 0
        )
        self._connection = sqlite3.connect(
            self.database_path, timeout=1.0, check_same_thread=False
        )
        self._connection.row_factory = sqlite3.Row
        if is_new_database:
            self._connection.execute("PRAGMA auto_vacuum=INCREMENTAL")
        self._connection.execute("PRAGMA journal_mode=WAL")
        self._connection.execute("PRAGMA synchronous=NORMAL")
        self._connection.execute("PRAGMA busy_timeout=1000")
        self._connection.execute("PRAGMA wal_autocheckpoint=32")
        self._connection.execute(
            f"PRAGMA journal_size_limit={self.wal_budget_bytes}"
        )
        self._initialize()
        self._loss_ledger = self._load_loss_ledger()
        page_size = int(self._connection.execute("PRAGMA page_size").fetchone()[0])
        self.database_page_limit = max(
            1, self.database_page_limit_bytes // page_size
        )
        self._connection.execute(
            f"PRAGMA max_page_count={self.database_page_limit}"
        )
        self._active_session: str | None = None
        self._last_prune_ns = 0
        self._pending_drops: dict[str, int] = {}
        self._storage_pressure = "normal"

    def _initialize(self) -> None:
        """Create the initial schema if this is a new database.

        Returns:
            None: The schema is ready for use.
        """
        with self._connection:
            self._connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS metadata (
                    key TEXT PRIMARY KEY, value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sessions (
                    id TEXT PRIMARY KEY, aircraft TEXT, simulator TEXT,
                    started_utc TEXT NOT NULL, ended_utc TEXT
                );
                CREATE TABLE IF NOT EXISTS sources (
                    source TEXT PRIMARY KEY, state TEXT NOT NULL,
                    detail TEXT NOT NULL, events INTEGER NOT NULL DEFAULT 0,
                    dropped INTEGER NOT NULL DEFAULT 0, last_utc TEXT,
                    collector_version TEXT, format_version INTEGER
                );
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    schema INTEGER NOT NULL, session_id TEXT NOT NULL,
                    source TEXT NOT NULL, sequence INTEGER NOT NULL,
                    utc TEXT NOT NULL, monotonic_ns INTEGER NOT NULL,
                    sim_time REAL, kind TEXT NOT NULL, severity TEXT NOT NULL,
                    quality TEXT NOT NULL, payload TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS events_session_time
                    ON events(session_id, monotonic_ns);
                CREATE INDEX IF NOT EXISTS events_source_sequence
                    ON events(session_id, source, sequence);
                CREATE TABLE IF NOT EXISTS history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    schema INTEGER NOT NULL, session_id TEXT NOT NULL,
                    source TEXT NOT NULL, sequence INTEGER NOT NULL,
                    utc TEXT NOT NULL, monotonic_ns INTEGER NOT NULL,
                    sim_time REAL, kind TEXT NOT NULL, severity TEXT NOT NULL,
                    quality TEXT NOT NULL, payload TEXT NOT NULL,
                    bucket_ns INTEGER NOT NULL,
                    UNIQUE(session_id, source, bucket_ns)
                );
                CREATE INDEX IF NOT EXISTS history_session_time
                    ON history(session_id, monotonic_ns);
                CREATE TABLE IF NOT EXISTS incidents (
                    id TEXT PRIMARY KEY, session_id TEXT NOT NULL,
                    utc TEXT NOT NULL, description TEXT NOT NULL,
                    kind TEXT NOT NULL, window_start INTEGER NOT NULL,
                    window_end INTEGER NOT NULL, sentry_id TEXT,
                    request_id TEXT UNIQUE
                );
                INSERT OR IGNORE INTO metadata(key, value)
                    VALUES('schema_version', '2');
                """
            )
        row = self._connection.execute(
            "SELECT value FROM metadata WHERE key='schema_version'"
        ).fetchone()
        if row is None or int(row[0]) > SCHEMA_VERSION:
            raise RuntimeError("Unsupported recorder database schema")
        if int(row[0]) < SCHEMA_VERSION:
            with self._connection:
                self._connection.execute(
                    "UPDATE metadata SET value=? WHERE key='schema_version'",
                    (str(SCHEMA_VERSION),),
                )

    def start_session(self, session_id: str, started_utc: str) -> str:
        """Start or resume the worker's current session.

        Args:
            session_id (str): Stable identifier for this recording session.
            started_utc (str): ISO-8601 UTC timestamp for session start.

        Returns:
            str: Existing interrupted session ID or the new session ID.
        """
        boot_identity = _boot_identity()
        with self._lock, self._connection:
            previous_boot = self._connection.execute(
                "SELECT value FROM metadata WHERE key='worker_boot_identity'"
            ).fetchone()
            interrupted = self._connection.execute(
                "SELECT id FROM sessions WHERE ended_utc IS NULL "
                "ORDER BY started_utc DESC LIMIT 1"
            ).fetchone()
            if interrupted is not None:
                same_epoch = (
                    previous_boot is not None
                    and str(previous_boot[0]) == boot_identity
                )
                if previous_boot is None:
                    last_event = self._connection.execute(
                        "SELECT MAX(monotonic_ns) FROM events WHERE session_id=?",
                        (str(interrupted[0]),),
                    ).fetchone()
                    last_monotonic_ns = (
                        int(last_event[0]) if last_event and last_event[0] is not None
                        else 0
                    )
                    same_epoch = self.monotonic_clock() >= last_monotonic_ns
                if same_epoch:
                    self._active_session = str(interrupted[0])
                    self._connection.execute(
                        "INSERT INTO metadata(key, value) VALUES(?, ?) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        ("worker_boot_identity", boot_identity),
                    )
                    return self._active_session
                self._connection.execute(
                    "UPDATE sessions SET ended_utc=? WHERE id=?",
                    (started_utc, str(interrupted[0])),
                )
            self._connection.execute(
                "INSERT OR IGNORE INTO sessions(id, started_utc) VALUES(?, ?)",
                (session_id, started_utc),
            )
            self._connection.execute(
                "INSERT INTO metadata(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                ("worker_boot_identity", boot_identity),
            )
        self._active_session = session_id
        return session_id

    def current_identity(self) -> tuple[str | None, str | None]:
        """Return the active session's known aircraft and simulator identity.

        Returns:
            tuple[str | None, str | None]: Aircraft and simulator identifiers.
        """
        if self._active_session is None:
            return None, None
        with self._lock:
            row = self._connection.execute(
                "SELECT aircraft, simulator FROM sessions WHERE id=?",
                (self._active_session,),
            ).fetchone()
        return (row[0], row[1]) if row is not None else (None, None)

    def current_process_identity(self) -> tuple[int | None, float | None]:
        """Return the latest positively observed simulator process identity.

        Returns:
            tuple[int | None, float | None]: Process ID and creation time.
        """
        if self._active_session is None:
            return None, None
        with self._lock:
            row = self._connection.execute(
                "SELECT payload FROM events WHERE session_id=? "
                "AND source='performance' AND kind='simulator_process' "
                "ORDER BY id DESC LIMIT 1",
                (self._active_session,),
            ).fetchone()
        if row is None:
            return None, None
        payload = json.loads(str(row[0]))
        pid = payload.get("pid")
        created = payload.get("created")
        return (
            pid if isinstance(pid, int) else None,
            created if isinstance(created, (int, float)) else None,
        )

    def rotate_session(self, session_id: str, started_utc: str) -> str:
        """Close the current flight session and start a detected new identity.

        Args:
            session_id (str): New stable session identifier.
            started_utc (str): UTC timestamp for the new session start.

        Returns:
            str: Identifier of the newly active session.
        """
        with self._lock, self._connection:
            if self._active_session is not None:
                self._connection.execute(
                    "UPDATE sessions SET ended_utc=? WHERE id=?",
                    (started_utc, self._active_session),
                )
            self._connection.execute(
                "INSERT INTO sessions(id, started_utc) VALUES(?, ?)",
                (session_id, started_utc),
            )
        self._active_session = session_id
        return session_id

    def set_identity(self, aircraft: str | None, simulator: str | None) -> None:
        """Update known simulator identity without splitting a session.

        Args:
            aircraft (str | None): Detected aircraft identifier, if known.
            simulator (str | None): Detected simulator identifier, if known.

        Returns:
            None: Existing known values are retained when inputs are unknown.
        """
        if self._active_session is None:
            return
        with self._lock, self._connection:
            self._connection.execute(
                "UPDATE sessions SET aircraft=COALESCE(?, aircraft), "
                "simulator=COALESCE(?, simulator) WHERE id=?",
                (aircraft or None, simulator or None, self._active_session),
            )

    def write_observation(self, observation: Observation) -> int:
        """Append one observation and return its database identifier.

        Args:
            observation (Observation): Collector observation to persist.

        Returns:
            int: The monotonically increasing database event identifier.

        Raises:
            RuntimeError: If no active session has been started.
        """
        if self._active_session is None:
            raise RuntimeError("Cannot write events without an active session")
        utc = observation.observed_utc or _utc_now()
        mono = observation.observed_monotonic_ns
        if mono is None:
            mono = self.monotonic_clock()
        safe_payload = observation.payload
        if observation.source in TEXT_DIAGNOSTIC_SOURCES:
            safe_payload = sanitize_diagnostic_payload(observation.payload)
        payload = json.dumps(safe_payload, separators=(",", ":"))
        if len(payload.encode("utf-8")) > MAX_OBSERVATION_BYTES:
            raise StorageCapacityError(
                f"Observation from {observation.source} exceeds the payload limit",
                exhausted=False,
            )
        try:
            with self._lock:
                self._prepare_capacity(mono)
                with self._connection:
                    row = self._connection.execute(
                        "SELECT COALESCE(MAX(sequence), 0) + 1 FROM events "
                        "WHERE session_id=? AND source=?",
                        (self._active_session, observation.source),
                    ).fetchone()
                    sequence = int(row[0])
                    parameters = (
                        SCHEMA_VERSION, self._active_session, observation.source,
                        sequence, utc, mono, observation.sim_time,
                        observation.kind, observation.severity, observation.quality,
                        payload,
                    )
                    cursor = self._connection.execute(
                        "INSERT INTO events(schema, session_id, source, sequence, "
                        "utc, monotonic_ns, sim_time, kind, severity, quality, "
                        "payload) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        parameters,
                    )
                    self._connection.execute(
                        "INSERT INTO sources(source, state, detail, events, dropped, "
                        "last_utc, format_version) "
                        "VALUES(?, 'recording', '', 1, 0, ?, ?) "
                        "ON CONFLICT(source) DO UPDATE SET events=events+1, "
                        "last_utc=?",
                        (observation.source, utc, SCHEMA_VERSION, utc),
                    )
                    self._maybe_store_sparse_history(
                        parameters, self._active_session, observation.source, mono
                    )
                    return int(cursor.lastrowid)
        except sqlite3.OperationalError as error:
            if "full" in str(error).lower():
                raise StorageCapacityError(
                    f"Recorder storage cannot accept more events: {error}"
                ) from error
            raise StorageUnavailableError(
                f"Recorder database write failed: {error}"
            ) from error

    def prune(self, now_monotonic_ns: int) -> tuple[int, int]:
        """Prune expired unpinned detail and expired sparse history.

        Args:
            now_monotonic_ns (int): Current monotonic time for the event stream.

        Returns:
            tuple[int, int]: Deleted detailed and sparse-history row counts.
        """
        detail_cutoff = now_monotonic_ns - (self.retention_seconds * 1_000_000_000)
        history_cutoff = now_monotonic_ns - (
            SPARSE_HISTORY_SECONDS * 1_000_000_000
        )
        deleted_events = 0
        deleted_history = 0
        for _pass in range(MAX_EVICTION_PASSES):
            if self._wal_bytes() >= self.wal_budget_bytes - MAX_OBSERVATION_BYTES:
                self._storage_pressure = "reader_pinned"
                break
            with self._lock, self._connection:
                history_cursor = self._connection.execute(
                    "DELETE FROM history WHERE id IN (SELECT id FROM history "
                    "WHERE monotonic_ns < ? ORDER BY monotonic_ns, id LIMIT ?)",
                    (history_cutoff, EVICTION_BATCH_ROWS),
                )
                events_cursor = self._connection.execute(
                    "DELETE FROM events WHERE id IN (SELECT e.id FROM events e "
                    "WHERE e.monotonic_ns < ? AND NOT EXISTS (SELECT 1 FROM "
                    "incidents i WHERE i.session_id=e.session_id AND "
                    "e.monotonic_ns BETWEEN i.window_start AND i.window_end) "
                    "ORDER BY e.monotonic_ns, e.id LIMIT ?)",
                    (detail_cutoff, EVICTION_BATCH_ROWS),
                )
            deleted_events += events_cursor.rowcount
            deleted_history += history_cursor.rowcount
            if events_cursor.rowcount == 0 and history_cursor.rowcount == 0:
                break
        self._last_prune_ns = now_monotonic_ns
        if deleted_events or deleted_history:
            self._compact_database()
        return deleted_events, deleted_history

    def _maybe_store_sparse_history(
        self,
        parameters: tuple[object, ...],
        session_id: str,
        source: str,
        monotonic_ns: int,
    ) -> None:
        """Keep one low-frequency baseline point for long-running sources.

        Args:
            parameters (tuple[object, ...]): Canonical event insert fields.
            session_id (str): Active session identifier.
            source (str): Event source identifier.
            monotonic_ns (int): Event monotonic timestamp.

        Returns:
            None: One eligible sparse trend point is inserted per minute.
        """
        if source not in {"performance", "simconnect"}:
            return
        bucket = monotonic_ns // SPARSE_HISTORY_INTERVAL_NS
        values = parameters + (bucket,)
        self._connection.execute(
            "INSERT OR IGNORE INTO history(schema, session_id, source, sequence, "
            "utc, monotonic_ns, sim_time, kind, severity, quality, payload, "
            "bucket_ns) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            values,
        )

    def _prepare_capacity(self, now_monotonic_ns: int) -> None:
        """Apply retention, reclaim space, and conservatively cap new writes.

        Args:
            now_monotonic_ns (int): Monotonic timestamp of the pending event.

        Returns:
            None: Space is available or StorageCapacityError is raised.

        Raises:
            StorageCapacityError: If pinned data or a long reader fills the quota.
            StorageUnavailableError: If SQLite cannot checkpoint safely.
        """
        if (
            self._last_prune_ns == 0
            or now_monotonic_ns - self._last_prune_ns >= RETENTION_CHECK_INTERVAL_NS
        ):
            self.prune(now_monotonic_ns)
        physical_bytes = self._database_bytes()
        soft_limit = int(self.database_budget_bytes * 0.85)
        if physical_bytes >= soft_limit:
            self._evict_unpinned_to_target(int(soft_limit * 0.8))
            self._compact_database()
            physical_bytes = self._database_bytes()
        wal_bytes = self._wal_bytes()
        page_count = int(self._connection.execute("PRAGMA page_count").fetchone()[0])
        free_pages = int(
            self._connection.execute("PRAGMA freelist_count").fetchone()[0]
        )
        if (
            wal_bytes >= self.wal_budget_bytes - ADMISSION_RESERVE_BYTES
            or physical_bytes >= self.database_budget_bytes - ADMISSION_RESERVE_BYTES
            or (page_count >= self.database_page_limit and free_pages == 0)
        ):
            self._compact_database()
            wal_bytes = self._wal_bytes()
            physical_bytes = self._database_bytes()
            page_count = int(
                self._connection.execute("PRAGMA page_count").fetchone()[0]
            )
            free_pages = int(
                self._connection.execute("PRAGMA freelist_count").fetchone()[0]
            )
            if (
                wal_bytes >= self.wal_budget_bytes - ADMISSION_RESERVE_BYTES
                or physical_bytes >= (
                    self.database_budget_bytes - ADMISSION_RESERVE_BYTES
                )
                or (page_count >= self.database_page_limit and free_pages == 0)
            ):
                self._storage_pressure = "capacity"
                raise StorageCapacityError(
                    "SQLite quota is full; pinned data prevents safe eviction"
                )
        if (
            physical_bytes < soft_limit
            and wal_bytes < self.wal_budget_bytes - ADMISSION_RESERVE_BYTES
        ):
            self._storage_pressure = "normal"

    def _evict_unpinned_to_target(self, target_bytes: int) -> None:
        """Evict old sparse and unpinned detail rows to meet a size target.

        Args:
            target_bytes (int): Desired aggregate SQLite file allocation.

        Returns:
            None: Oldest eligible rows are deleted until target or no candidates.
        """
        for _pass in range(MAX_EVICTION_PASSES):
            if self._database_bytes() <= target_bytes:
                return
            if self._wal_bytes() >= self.wal_budget_bytes - MAX_OBSERVATION_BYTES:
                self._storage_pressure = "reader_pinned"
                return
            with self._lock, self._connection:
                history = self._connection.execute(
                    "DELETE FROM history WHERE id IN (SELECT id FROM history "
                    "ORDER BY monotonic_ns, id LIMIT ?)",
                    (EVICTION_BATCH_ROWS,),
                )
                if history.rowcount == 0:
                    detail = self._connection.execute(
                        "DELETE FROM events WHERE id IN (SELECT e.id FROM events e "
                        "WHERE NOT EXISTS (SELECT 1 FROM incidents i WHERE "
                        "i.session_id=e.session_id AND e.monotonic_ns BETWEEN "
                        "i.window_start AND i.window_end) "
                        "ORDER BY e.monotonic_ns, e.id LIMIT ?)",
                        (EVICTION_BATCH_ROWS,),
                    )
                    if detail.rowcount == 0:
                        self._storage_pressure = "pinned"
                        return
            self._compact_database()
        self._storage_pressure = "pressure"

    def _compact_database(self) -> None:
        """Checkpoint the WAL and incrementally release free database pages.

        Returns:
            None: Eligible WAL frames and free pages are reclaimed.
        """
        with self._lock:
            try:
                self._connection.execute("PRAGMA wal_checkpoint(PASSIVE)")
                self._connection.execute(
                    f"PRAGMA incremental_vacuum({VACUUM_PAGE_BATCH})"
                )
                self._connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.OperationalError as error:
                if "locked" in str(error).lower() or "busy" in str(error).lower():
                    self._storage_pressure = "reader_pinned"
                    return
                raise StorageUnavailableError(
                    f"SQLite checkpoint failed: {error}"
                ) from error

    def _database_bytes(self) -> int:
        """Measure the physical SQLite, WAL, and shared-memory files.

        Returns:
            int: Aggregate allocated file bytes currently used by SQLite.
        """
        return sum(
            path.stat().st_size
            for path in self.data_directory.glob("recorder.sqlite3*")
            if path.exists()
        )

    def _wal_bytes(self) -> int:
        """Measure the active write-ahead log allocation.

        Returns:
            int: WAL file size, or zero when no WAL is present.
        """
        path = self.data_directory / "recorder.sqlite3-wal"
        return path.stat().st_size if path.exists() else 0

    def update_source(
        self, source: str, state: str, detail: str, dropped: int
    ) -> None:
        """Persist current collector health and reported losses.

        Args:
            source (str): Collector source identifier.
            state (str): Current collector state.
            detail (str): Human-readable source status.
            dropped (int): Total dropped samples reported by the collector.

        Returns:
            None: Source status is updated durably.
        """
        safe_detail = sanitize_diagnostic_payload({"detail": detail})["detail"]
        detail = safe_detail if isinstance(safe_detail, str) else ""
        with self._lock, self._connection:
            detail = detail[:1000]
            self._connection.execute(
                "INSERT INTO sources(source, state, detail, events, dropped) "
                "VALUES(?, ?, ?, 0, ?) ON CONFLICT(source) DO UPDATE SET "
                "state=excluded.state, detail=excluded.detail, "
                "dropped=MAX(sources.dropped, excluded.dropped)",
                (source, state, detail, dropped),
            )

    def record_loss(self, source: str, dropped: int, reason: str) -> None:
        """Durably account persistence losses in a bounded sidecar ledger.

        Args:
            source (str): Source whose samples could not be preserved.
            dropped (int): Number of known lost observations.
            reason (str): Capacity or database failure reason.

        Returns:
            None: Loss totals survive process restart even when SQLite is full.

        Raises:
            StorageUnavailableError: If the small sidecar ledger cannot be saved.
        """
        if dropped <= 0:
            return
        reason = sanitize_diagnostic_payload({"reason": reason})["reason"]
        reason = reason if isinstance(reason, str) else ""
        with self._lock:
            entry = self._loss_ledger.get(source, {"dropped": 0, "reason": ""})
            total = int(entry["dropped"]) + dropped
            self._loss_ledger[source] = {
                "dropped": total, "reason": reason[:500],
            }
            self._save_loss_ledger()
            try:
                self.update_source(source, "degraded", reason, total)
            except (OSError, sqlite3.Error, StorageCapacityError):
                self._storage_pressure = "capacity"

    def _load_loss_ledger(self) -> dict[str, dict[str, object]]:
        """Load and validate the bounded loss sidecar if it exists.

        Returns:
            dict[str, dict[str, object]]: Per-source cumulative loss details.

        Raises:
            StorageUnavailableError: If the sidecar exceeds its bounds or is invalid.
        """
        return _read_loss_ledger(self.loss_ledger_path)

    def _save_loss_ledger(self) -> None:
        """Atomically replace the small loss ledger and flush it to disk.

        Returns:
            None: The complete cumulative loss ledger is durably replaced.

        Raises:
            StorageUnavailableError: If the sidecar cannot be written safely.
        """
        temporary: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", prefix=".losses-",
                dir=self.data_directory, delete=False,
            ) as output:
                temporary = Path(output.name)
                json.dump(self._loss_ledger, output, separators=(",", ":"))
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, self.loss_ledger_path)
            if os.name != "nt":
                self.loss_ledger_path.chmod(0o600)
        except OSError as error:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
            raise StorageUnavailableError(
                f"Recorder could not persist its loss ledger: {error}"
            ) from error

    def mark_incident(
        self,
        incident_id: str,
        utc: str,
        description: str,
        kind: str,
        pre_ns: int,
        post_ns: int,
        request_id: str | None,
        monotonic_ns: int | None = None,
    ) -> JsonObject:
        """Create an incident around the current monotonic time.

        Args:
            incident_id (str): New stable incident identifier.
            utc (str): UTC timestamp of the mark.
            description (str): User supplied incident description.
            kind (str): Incident source such as manual or anomaly.
            pre_ns (int): Nanoseconds to retain before the mark.
            post_ns (int): Nanoseconds to retain after the mark.
            request_id (str | None): Optional idempotency key.
            monotonic_ns (int | None): Optional deterministic event time.

        Returns:
            JsonObject: The durable incident row.

        Raises:
            RuntimeError: If no active recording session exists.
        """
        if self._active_session is None:
            raise RuntimeError("Cannot mark incident without active session")
        now = monotonic_ns if monotonic_ns is not None else self.monotonic_clock()
        with self._lock, self._connection:
            if request_id:
                prior = self._connection.execute(
                    "SELECT * FROM incidents WHERE request_id=?", (request_id,)
                ).fetchone()
                if prior is not None:
                    return _row_object(prior)
            self._connection.execute(
                "INSERT INTO incidents(id, session_id, utc, description, kind, "
                "window_start, window_end, request_id) VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
                (incident_id, self._active_session, utc, description, kind,
                 now - pre_ns, now + post_ns, request_id),
            )
            row = self._connection.execute(
                "SELECT * FROM incidents WHERE id=?", (incident_id,)
            ).fetchone()
            return _row_object(row)

    def describe_incident(
        self, incident_id: str, description: str, sentry_id: str | None
    ) -> JsonObject:
        """Update descriptive incident metadata.

        Args:
            incident_id (str): Incident to update.
            description (str): Replacement short description.
            sentry_id (str | None): Optional external tracking identifier.

        Returns:
            JsonObject: Updated incident row.

        Raises:
            KeyError: If the incident identifier does not exist.
        """
        with self._lock, self._connection:
            self._connection.execute(
                "UPDATE incidents SET description=?, sentry_id=? WHERE id=?",
                (description, sentry_id, incident_id),
            )
            row = self._connection.execute(
                "SELECT * FROM incidents WHERE id=?", (incident_id,)
            ).fetchone()
            if row is None:
                raise KeyError(incident_id)
            return _row_object(row)

    def finish_session(self, ended_utc: str) -> None:
        """Mark the active session as ended during graceful shutdown.

        Args:
            ended_utc (str): ISO-8601 UTC timestamp for session end.

        Returns:
            None: Session closure is persisted.
        """
        if self._active_session is None:
            return
        with self._lock, self._connection:
            self._connection.execute(
                "UPDATE sessions SET ended_utc=? WHERE id=?",
                (ended_utc, self._active_session),
            )

    def status(self) -> tuple[list[JsonObject], int, int]:
        """Return source rows, event count, and database allocation.

        Returns:
            tuple[list[JsonObject], int, int]: Source statuses, event count,
                and total bytes used by the database and its WAL.
        """
        with self._lock:
            sources = [
                _row_object(row) for row in self._connection.execute(
                    "SELECT source, state, detail, events, dropped, last_utc, "
                    "collector_version, format_version FROM sources ORDER BY source"
                )
            ]
            sources = _merge_loss_ledger(sources, self._loss_ledger)
            count = int(self._connection.execute(
                "SELECT COUNT(*) FROM events"
            ).fetchone()[0])
        bytes_used = self._data_bytes()
        return sources, count, bytes_used

    @property
    def storage_pressure(self) -> str:
        """Return the latest bounded-storage pressure state.

        Returns:
            str: normal, pressure, pinned, reader_pinned, or capacity.
        """
        return self._storage_pressure

    def _data_bytes(self) -> int:
        """Measure user data, artifacts, and SQLite files under the profile.

        Returns:
            int: Physical bytes used under the recorder data root.
        """
        return sum(
            path.stat().st_size for path in self.data_directory.rglob("*")
            if path.is_file()
        )

    def command(self, name: str, arguments: JsonObject) -> JsonObject:
        """Execute a validated read command against durable rows.

        Args:
            name (str): Supported query command.
            arguments (JsonObject): Validated command parameters.

        Returns:
            JsonObject: Command response.

        Raises:
            ValueError: If pagination values are invalid.
            KeyError: If the requested incident does not exist.
        """
        if name == "events":
            after_id = int(arguments.get("after_id", 0))
            limit = int(arguments.get("limit", 500))
            if after_id < 0 or not 1 <= limit <= MAX_EVENT_PAGE:
                raise ValueError("Invalid event pagination")
            session_id = arguments.get("session_id")
            sql = "SELECT * FROM events WHERE id>?"
            params: list[object] = [after_id]
            if isinstance(session_id, str):
                sql += " AND session_id=?"
                params.append(session_id)
            sql += " ORDER BY id LIMIT ?"
            params.append(limit)
            with self._lock:
                rows = list(self._connection.execute(sql, params))
            events = [_event_object(row) for row in rows]
            return {"events": events, "last_id": events[-1]["id"] if events else after_id}
        if name == "sessions":
            with self._lock:
                rows = list(self._connection.execute("SELECT * FROM sessions ORDER BY started_utc"))
            return {"sessions": [_row_object(row) for row in rows]}
        if name == "incidents":
            with self._lock:
                rows = list(self._connection.execute("SELECT * FROM incidents ORDER BY utc"))
            return {"incidents": [_row_object(row) for row in rows]}
        if name == "describe":
            incident_id = str(arguments["incident_id"])
            return {"incident": self.describe_incident(
                incident_id, str(arguments["description"]),
                _optional_text(arguments.get("sentry_id"))
            )}
        raise ValueError(f"Unsupported storage command: {name}")

    def close(self) -> None:
        """Close SQLite cleanly after pending transactions finish.

        Returns:
            None: The database connection is closed.
        """
        with self._lock:
            self._connection.execute("PRAGMA wal_checkpoint(PASSIVE)")
            self._connection.close()


class RecordingReader:
    """Open consistent read-only snapshots for archive consumers."""

    def __init__(self, data_directory: Path) -> None:
        """Create a reader for a recorder data directory.

        Args:
            data_directory (Path): Recorder data directory.

        Returns:
            None: The reader stores the database path.
        """
        self.database_path = data_directory / "recorder.sqlite3"

    @contextmanager
    def incident_snapshot(
        self, incident_id: str
    ) -> Iterator["IncidentSnapshot"]:
        """Stream an incident and its bounded time-window events.

        Args:
            incident_id (str): Identifier of the incident to snapshot.

        Yields:
            IncidentSnapshot: Consistent snapshot with event iterator and sources.

        Returns:
            Iterator['IncidentSnapshot']: Context-managed consistent snapshot.

        Raises:
            KeyError: If the incident does not exist.
        """
        connection = sqlite3.connect(
            f"file:{self.database_path}?mode=ro", uri=True, timeout=5.0
        )
        connection.row_factory = sqlite3.Row
        connection.execute("BEGIN")
        row = connection.execute(
            "SELECT * FROM incidents WHERE id=?", (incident_id,)
        ).fetchone()
        if row is None:
            connection.close()
            raise KeyError(incident_id)
        incident = _row_object(row)
        sources = [
            _row_object(source) for source in connection.execute("SELECT * FROM sources")
        ]
        sources = _merge_loss_ledger(
            sources, _read_loss_ledger(self.database_path.parent / "storage.losses.json")
        )
        try:
            yield IncidentSnapshot(connection, incident, sources)
        finally:
            connection.close()


class IncidentSnapshot:
    """Expose an incident's event window through a pinned SQLite read view."""

    def __init__(
        self, connection: sqlite3.Connection, incident: JsonObject,
        sources: list[JsonObject]
    ) -> None:
        """Keep the read transaction and selected metadata together.

        Args:
            connection (sqlite3.Connection): Open snapshot connection.
            incident (JsonObject): Incident metadata row.
            sources (list[JsonObject]): Source status metadata rows.

        Returns:
            None: The snapshot is ready to stream.
        """
        self.incident = incident
        self.sources = sources
        self._connection = connection

    @property
    def events(self) -> Iterator[JsonObject]:
        """Stream events from the incident's configured monotonic time window.

        Returns:
            Iterator[JsonObject]: Ordered event rows with decoded JSON payloads.
        """
        cursor = self._connection.execute(
            "SELECT * FROM ("
            "SELECT e.id, e.schema, e.session_id, e.source, e.sequence, e.utc, "
            "e.monotonic_ns, e.sim_time, e.kind, e.severity, e.quality, "
            "e.payload, 'detail' AS record_level FROM events e "
            "WHERE e.session_id=? AND e.monotonic_ns BETWEEN ? AND ? "
            "UNION ALL "
            "SELECT h.id, h.schema, h.session_id, h.source, h.sequence, h.utc, "
            "h.monotonic_ns, h.sim_time, h.kind, h.severity, h.quality, "
            "h.payload, 'history' AS record_level FROM history h "
            "WHERE h.session_id=? AND h.monotonic_ns BETWEEN ? AND ? "
            "AND NOT EXISTS (SELECT 1 FROM events e WHERE "
            "e.session_id=h.session_id AND e.source=h.source "
            "AND e.monotonic_ns >= h.bucket_ns * ? "
            "AND e.monotonic_ns < (h.bucket_ns + 1) * ?)) "
            "ORDER BY monotonic_ns, id",
            (
                self.incident["session_id"], self.incident["window_start"],
                self.incident["window_end"], self.incident["session_id"],
                self.incident["window_start"], self.incident["window_end"],
                SPARSE_HISTORY_INTERVAL_NS, SPARSE_HISTORY_INTERVAL_NS,
            ),
        )
        total_bytes = 0
        for index, row in enumerate(cursor, start=1):
            event = _event_object(row)
            total_bytes += len(json.dumps(event, separators=(",", ":")).encode())
            if index > MAX_SNAPSHOT_EVENTS or total_bytes > MAX_SNAPSHOT_BYTES:
                raise SnapshotLimitError(
                    "Incident snapshot exceeds its event or byte limit"
                )
            yield event


def _utc_now() -> str:
    """Return an ISO-8601 UTC timestamp.

    Returns:
        str: Current UTC timestamp with a Z suffix.
    """
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _boot_identity() -> str:
    """Return a stable-enough host boot marker for monotonic timestamp epochs.

    Returns:
        str: OS boot identifier or a conservative wall/uptime estimate.
    """
    if os.name == "posix":
        boot_path = Path("/proc/sys/kernel/random/boot_id")
        try:
            if boot_path.is_file():
                return boot_path.read_text(encoding="ascii").strip()
        except OSError:
            pass
    estimated_boot = int((time.time() - time.monotonic()) // 60)
    return f"estimated-boot-{estimated_boot}"


def _read_loss_ledger(path: Path) -> dict[str, dict[str, object]]:
    """Read and validate the bounded loss sidecar.

    Args:
        path (Path): Sidecar path under the recorder data root.

    Returns:
        dict[str, dict[str, object]]: Validated per-source counters.

    Raises:
        StorageUnavailableError: If the existing sidecar is malformed.
    """
    if not path.exists():
        return {}
    try:
        content = path.read_bytes()
        if len(content) > 65_536:
            raise ValueError("Loss ledger exceeds 64 KiB")
        decoded = json.loads(content)
    except (OSError, UnicodeError, ValueError) as error:
        raise StorageUnavailableError(
            f"Recorder loss ledger is unreadable: {error}"
        ) from error
    if not isinstance(decoded, dict):
        raise StorageUnavailableError("Recorder loss ledger is malformed")
    validated: dict[str, dict[str, object]] = {}
    for source, value in decoded.items():
        if not (
            isinstance(source, str) and len(source) <= 80
            and isinstance(value, dict)
            and type(value.get("dropped")) is int
            and value["dropped"] >= 0
            and isinstance(value.get("reason"), str)
        ):
            raise StorageUnavailableError("Recorder loss ledger is malformed")
        validated[source] = {
            "dropped": value["dropped"],
            "reason": value["reason"][:500],
        }
    return validated


def _merge_loss_ledger(
    sources: list[JsonObject], ledger: dict[str, dict[str, object]]
) -> list[JsonObject]:
    """Overlay durable sidecar losses on source status rows.

    Args:
        sources (list[JsonObject]): Source status records from SQLite.
        ledger (dict[str, dict[str, object]]): Sidecar loss counters.

    Returns:
        list[JsonObject]: Source rows with the largest known loss totals.
    """
    by_name = {str(source.get("source", "")): source for source in sources}
    for name, entry in ledger.items():
        dropped = int(entry["dropped"])
        reason = str(entry["reason"])
        existing = by_name.get(name)
        if existing is None:
            existing = {
                "source": name, "state": "degraded", "detail": reason,
                "events": 0, "dropped": dropped, "last_utc": None,
                "collector_version": None, "format_version": SCHEMA_VERSION,
            }
            sources.append(existing)
            by_name[name] = existing
        else:
            old_drops = existing.get("dropped", 0)
            old_total = old_drops if isinstance(old_drops, int) else 0
            existing["dropped"] = max(old_total, dropped)
            if dropped > old_total:
                existing["state"] = "degraded"
                existing["detail"] = reason
    return sources


def _row_object(row: sqlite3.Row | None) -> JsonObject:
    """Convert a sqlite row into a JSON-compatible dictionary.

    Args:
        row (sqlite3.Row | None): Row returned by sqlite.

    Returns:
        JsonObject: JSON-safe row, or an empty object for a missing row.
    """
    return {} if row is None else dict(row)


def _event_object(row: sqlite3.Row) -> JsonObject:
    """Decode an event row payload into JSON-safe fields.

    Args:
        row (sqlite3.Row): Persisted event row.

    Returns:
        JsonObject: Event object with decoded payload.
    """
    event = dict(row)
    event["payload"] = json.loads(str(event["payload"]))
    return event


def _optional_text(value: object) -> str | None:
    """Return a string input or None for absent optional text.

    Args:
        value (object): Candidate command argument.

    Returns:
        str | None: String value when valid, otherwise None.
    """
    return value if isinstance(value, str) else None
