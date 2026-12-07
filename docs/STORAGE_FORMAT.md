# Recorder storage format

## Local database

The worker stores metadata and observations in `recorder.sqlite3`, using SQLite
WAL transactions. The database is local to the recorder data directory. WAL
mode lets an archive reader pin a read-only snapshot while the worker continues
appending events. `metadata.schema_version` identifies the database format.
Version 2 adds the sparse `history` table to version 1 databases. The migration
is additive and does not rewrite the database. Unknown future versions are
rejected instead of being opened for writes.

`sessions` records one continuous recorder session, with detected aircraft and
simulator identities. On an unexpected worker exit, its session remains
unclosed and the next worker resumes it. A graceful stop writes `ended_utc`,
so a later explicit start creates a new session. Temporary input loss does not
split a session. Confirmed aircraft changes and a newly observed simulator
process identity start a new session. The worker stores a host boot identity;
after a reboot it closes the unclosed prior session before recording more
monotonic timestamps. Linux uses the kernel boot UUID. Other platforms use a
wall-clock/uptime estimate, which can conservatively split a session if the
clock shifts. `sources` retains each collector's latest state and cumulative
reported drops.

`events` is append-only. Every row has a schema version, session/source IDs,
per-source sequence, UTC and monotonic timestamps, optional simulator time,
kind, severity, quality, and JSON payload. UTC is for human timelines;
monotonic nanoseconds define ordering and incident windows. Simulator time is
kept as an independent optional clock because it can pause or jump. Payloads
are encoded as compact UTF-8 JSON and capped at 16 KiB per observation. For
SimBridge, Windows, and Coherent textual diagnostics, the recorder removes
recognized credential values while preserving the original field structure,
metrics, identities, and relative FDR artifact paths. Event reads are ordered
by database ID and paginated with an exclusive `after_id`; one IPC page is
limited to 20 rows.

`history` keeps one performance or SimConnect observation per source per
minute for up to six hours. It provides sparse trend context after detailed
rows age out. Detailed rows are retained for at least the configured pre-event
window (30 minutes by default). A marked incident exempts every detailed row
inside its window from both age and size eviction. A snapshot uses the pinned
incident rows and includes a sparse history row only when no detailed data for
that source and minute remains.

`incidents` stores manual or anomaly markers, an idempotency key when supplied,
and the selected monotonic window. Markers do not stop the flight or recorder.
An incident window is available immediately and can include post-mark events
as they arrive. Archive readers select the event window using one consistent
SQLite read transaction. FDR artifact references remain relative POSIX paths
inside the data directory; source files live under `artifacts/fdr`.

## Recovery and resource bounds

SQLite journaling recovers committed transactions after process termination.
The worker does not keep a flight's event history in memory: each collector has
a serial owner, reports are capped at 16 observations, and a 32-report queue
feeds the single SQLite writer. Queue loss, oversized payloads, and database
losses increment source drop counts. A bounded `storage.losses.json` sidecar
retains those counters if SQLite itself cannot accept a status update. The
worker surfaces a degraded source and stops collection when the database is
locked or the hard quota is reached; it does not claim that rejected rows were
saved.

The global configured disk budget is divided between subsystems. SQLite and
its WAL may allocate at most 20% of the global budget. The FDR cache is capped
at 75%; the remaining 5% covers settings and small metadata files. Within the
SQLite allowance, a page-count ceiling limits the database file, the WAL is
limited to 5%, and a control reserve is kept for source/drop metadata. At 85%
of the SQLite allowance, the writer first prunes sparse history and then the
oldest detailed rows outside all incident windows. It checkpoints and
incrementally vacuums eligible pages. If pinned incidents or an open reader
prevent safe reclamation, event admission stops before the hard ceiling and
loss counts are written to the sidecar. Status reports total data-root bytes,
the configured global budget, and current storage pressure.

New databases enable incremental auto-vacuum. Version 1 databases are upgraded
additively to version 2 without a full VACUUM, avoiding a temporary second copy
of a large database. Their existing high-water file size is not immediately
reduced; free pages are reused, and an operator-initiated full VACUUM would
need temporary space comparable to the database size. The database and WAL
allocation remain subject to the page and admission limits during normal
recording.

Incident snapshots stream at most 100,000 rows and 256 MiB of encoded event
data. If either limit is reached, export fails explicitly instead of returning
a partial incident. A consumer that leaves a snapshot context open can delay
WAL truncation; the worker bounds resulting WAL growth and stops admission if
safe checkpointing cannot resume. Corrupt databases, unsupported schemas, and
malformed loss ledgers are preserved for diagnosis rather than overwritten.

## IPC

The worker listens only on IPv4 loopback at a deterministic per-profile port.
It loads a random 256-bit bearer token from `worker.token`, and clients send one
length-prefixed JSON request per connection. Frames are capped at 1 MiB and
connections have short timeouts. The endpoint exposes only the fixed status,
events, sessions, incidents, mark, describe, and stop commands. It has no
general command execution facility. Clients can reconnect after disconnection;
only an explicit `ensure_running()` call starts the worker.
