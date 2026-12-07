# Project: FBW Recorder
# Repository: https://github.com/klusik/fbw_recorder
# File: src/fbw_recorder/services/archive.py
# Module Type: Service
# Purpose: Create and validate private FBW support archives.
# Responsibilities: Snapshot streaming, atomic export and offline archive reads.
# Author: Rudolf Klusal
# License: GPL-3.0-only

"""Bounded, integrity-checked support archive export and import."""

import hashlib
import json
import os
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from fbw_recorder.models.records import JsonObject, JsonValue
from fbw_recorder.repositories.storage import RecordingReader
from fbw_recorder.services.redaction import redact_object


# Type: int; Units: schema version; Scope: support archive format.
# Consumers: export and import. Rationale: explicit compatibility boundary.
_ARCHIVE_SCHEMA = 1
# Type: int; Units: bytes; Scope: imported archive.
# Consumers: ZIP validation. Rationale: cap declared expanded archive data.
_MAX_ARCHIVE_BYTES = 2 * 1024 * 1024 * 1024
# Type: int; Units: bytes; Scope: one archive member.
# Consumers: export and import. Rationale: bound large or abusive members.
_MAX_MEMBER_BYTES = 512 * 1024 * 1024
# Type: int; Units: entries; Scope: imported archive.
# Consumers: ZIP validation. Rationale: cap directory and checksum work.
_MAX_MEMBERS = 4096
# Type: int; Units: expanded/compressed ratio; Scope: imported archive.
# Consumers: ZIP validation. Rationale: reject extreme compression bombs.
_MAX_RATIO = 200
# Type: int; Units: bytes; Scope: import metadata.
# Consumers: manifest/checksum parser. Rationale: keep metadata reads bounded.
_MAX_METADATA_BYTES = 2 * 1024 * 1024
# Type: int; Units: bytes; Scope: archive streaming.
# Consumers: SHA-256 verification. Rationale: bounded hashing memory use.
_HASH_CHUNK_BYTES = 1024 * 1024
# Type: int; Units: files; Scope: one support archive.
# Consumers: raw FDR inclusion. Rationale: bound manifest and ZIP entry count.
_MAX_RAW_FDR_FILES = 1024
# Type: int; Units: characters; Scope: artifact references in persisted rows.
# Consumers: raw FDR path collection. Rationale: bound path set memory and work.
_MAX_ARTIFACT_PATH_CHARS = 4096
# Type: int; Units: rows; Scope: support report.
# Consumers: timeline highlights. Rationale: keep report size predictable.
_MAX_REPORT_HIGHLIGHTS = 100
# Type: int; Units: event rows; Scope: one import page.
# Consumers: SupportArchive.read_events. Rationale: prevent caller-sized pages.
_MAX_READ_EVENTS = 5000
# Type: int; Units: bytes; Scope: one timeline line.
# Consumers: archive event parser. Rationale: bound row decoding memory.
_MAX_EVENT_LINE_BYTES = 1024 * 1024


class ArchiveError(RuntimeError):
    """Raised when an archive cannot be safely created or opened."""


@dataclass(frozen=True)
class SupportArchive:
    """Validated read-only view over an imported support archive.

    Attributes:
        path (Path): Source archive path.
        manifest (JsonObject): Validated manifest metadata.
    """

    path: Path
    manifest: JsonObject

    def read_events(self, limit: int) -> list[JsonObject]:
        """Read at most ``limit`` timeline records from the archive.

        Args:
            limit (int): Maximum number of decoded events to return.

        Returns:
            list[JsonObject]: Timeline records in archive order.

        Raises:
            ArchiveError: If timeline content is malformed.
        """
        if not 0 <= limit <= _MAX_READ_EVENTS:
            raise ValueError("limit must be between zero and the page maximum")
        result: list[JsonObject] = []
        try:
            with zipfile.ZipFile(self.path, "r") as archive:
                with archive.open("timeline.jsonl", "r") as stream:
                    while line := stream.readline(_MAX_EVENT_LINE_BYTES + 1):
                        if len(result) >= limit:
                            break
                        if len(line) > _MAX_EVENT_LINE_BYTES:
                            raise ArchiveError("timeline row exceeds size limit")
                        decoded = json.loads(line, object_pairs_hook=_unique_object)
                        if not isinstance(decoded, dict):
                            raise ArchiveError("timeline row is not an object")
                        result.append(decoded)
        except ArchiveError:
            raise
        except Exception as error:
            raise ArchiveError("unable to read archive timeline") from error
        return result


def export_recorded_incident(
    data_directory: Path,
    incident_id: str,
    destination: Path,
    *,
    include_raw_fdr: bool = False,
) -> Path:
    """Export a consistent incident snapshot to an atomic ZIP archive.

    The default export redacts structured records using a conservative field
    allowlist. Raw FDR is included only with explicit opt-in and is labeled as
    unredacted source material with its original relative path.

    Args:
        data_directory (Path): Recorder data directory.
        incident_id (str): Incident identifier to export.
        destination (Path): Final ZIP path.
        include_raw_fdr (bool): Explicitly include available raw FDR artifacts.

    Returns:
        Path: Destination of the completed archive.

    Raises:
        ArchiveError: If snapshot assembly or atomic completion fails.
    """
    temporary_path: Path | None = None
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{destination.name}.", suffix=".tmp", dir=destination.parent
        )
        os.close(descriptor)
        temporary_path = Path(temporary_name)
        reader = RecordingReader(data_directory)
        with reader.incident_snapshot(incident_id) as snapshot:
            hashes: dict[str, str] = {}
            event_count = 0
            artifact_candidate_count = 0
            timeline_bytes = 0
            source_evidence: dict[str, JsonObject] = {}
            highlights: list[str] = []
            aircraft = ""
            simulator = ""
            aircraft_version = ""
            dropped = sum(
                source.get("dropped", 0)
                for source in snapshot.sources
                if isinstance(source.get("dropped", 0), int)
            )
            raw_artifact_paths: list[str] = []
            raw_artifact_seen: set[str] = set()
            incident = redact_object(snapshot.incident)
            sources = [redact_object(source) for source in snapshot.sources]
            with zipfile.ZipFile(
                temporary_path, "w", compression=zipfile.ZIP_DEFLATED,
                compresslevel=6,
            ) as archive:
                digest = hashlib.sha256()
                with archive.open("timeline.jsonl", "w") as member:
                    for row in snapshot.events:
                        safe_row = redact_object(row)
                        payload = row.get("payload")
                        if isinstance(payload, dict):
                            if not aircraft and isinstance(payload.get("aircraft"), str):
                                aircraft = str(payload["aircraft"])
                            if not simulator and isinstance(payload.get("simulator"), str):
                                simulator = str(payload["simulator"])
                            if (
                                not aircraft_version
                                and row.get("source") == "aircraft"
                                and isinstance(payload.get("version"), str)
                            ):
                                aircraft_version = str(payload["version"])
                            artifact_path = payload.get("artifact")
                            if isinstance(artifact_path, str):
                                artifact_candidate_count += 1
                                if (
                                    artifact_path not in raw_artifact_seen
                                    and len(artifact_path) <= _MAX_ARTIFACT_PATH_CHARS
                                    and len(raw_artifact_paths) < _MAX_RAW_FDR_FILES
                                ):
                                    raw_artifact_paths.append(artifact_path)
                                    raw_artifact_seen.add(artifact_path)
                        source_name = str(row.get("source", "unknown"))
                        source_range = source_evidence.setdefault(
                            source_name,
                            {"source": source_name, "events": 0,
                             "first_utc": row.get("utc", ""),
                             "last_utc": row.get("utc", "")},
                        )
                        source_range["events"] = int(source_range["events"]) + 1
                        source_range["last_utc"] = row.get("utc", "")
                        kind = str(row.get("kind", ""))
                        severity = str(row.get("severity", ""))
                        if (
                            len(highlights) < _MAX_REPORT_HIGHLIGHTS
                            and (severity in {"warning", "error"}
                                 or kind in {"efb_liveness_timeout", "anomaly"})
                        ):
                            highlights.append(
                                f"{row.get('utc', 'unknown')} {source_name}: "
                                f"{kind} ({severity})"
                            )
                        encoded = (
                            json.dumps(
                                safe_row, ensure_ascii=False,
                                separators=(",", ":"), sort_keys=True,
                            ).encode("utf-8") + b"\n"
                        )
                        timeline_bytes += len(encoded)
                        if timeline_bytes > _MAX_ARCHIVE_BYTES - _MAX_METADATA_BYTES:
                            raise ArchiveError("event timeline exceeds archive limit")
                        member.write(encoded)
                        digest.update(encoded)
                        event_count += 1
                hashes["timeline.jsonl"] = digest.hexdigest()
                if include_raw_fdr:
                    raw_files = _add_raw_artifacts(
                        archive,
                        data_directory,
                        raw_artifact_paths,
                        hashes,
                        _MAX_ARCHIVE_BYTES - _MAX_METADATA_BYTES - timeline_bytes,
                    )
                else:
                    raw_files = []
                raw_fdr_omitted_count = max(
                    0, artifact_candidate_count - len(raw_files)
                ) if include_raw_fdr else 0
                report = _make_report(
                    incident, sources, event_count,
                    [str(item["archive_path"]) for item in raw_files],
                    highlights, aircraft, simulator, aircraft_version,
                    include_raw_fdr, raw_fdr_omitted_count,
                )
                _write_hashed(archive, "report.md", report.encode("utf-8"), hashes)
                manifest: JsonObject = {
                    "schema": _ARCHIVE_SCHEMA,
                    "incident": incident,
                    "sources": sources,
                    "source_evidence": list(source_evidence.values()),
                    "files": [
                        {"path": name, "sha256": value}
                        for name, value in sorted(hashes.items())
                    ],
                    "event_count": event_count,
                    "drops": dropped,
                    "raw_fdr_included": include_raw_fdr,
                    "raw_fdr_files": raw_files,
                    "raw_fdr_omitted_count": raw_fdr_omitted_count,
                    "raw_fdr_candidate_count": artifact_candidate_count,
                    "raw_fdr_exclusion_reason": (
                        "Raw FDR was excluded because opt-in was not selected."
                        if not include_raw_fdr
                        else (
                            "Some referenced files were missing, unsafe, oversized, "
                            "or exceeded the bounded inclusion cap."
                            if raw_fdr_omitted_count else ""
                        )
                    ),
                    "missing": [
                        {"source": source.get("source", "unknown"),
                         "reason": (
                             source.get("detail", "unavailable")
                             if source.get("state") in {"unavailable", "disconnected"}
                             else "No events from this source in the incident window."
                         )}
                        for source in sources
                        if (
                            source.get("state") in {"unavailable", "disconnected"}
                            or source.get("source") not in source_evidence
                        )
                    ],
                    "privacy": {
                        "default_redaction": not include_raw_fdr,
                        "raw_fdr_warning": (
                            "Raw FDR may contain sensitive data and is not redacted."
                            if include_raw_fdr else ""
                        ),
                    },
                }
                manifest_bytes = json.dumps(
                    manifest, ensure_ascii=False, indent=2, sort_keys=True
                ).encode("utf-8")
                archive.writestr("manifest.json", manifest_bytes)
                checksum_text = "".join(
                    f"{value}  {name}\n" for name, value in sorted(hashes.items())
                )
                archive.writestr("checksums.sha256", checksum_text)
        os.replace(temporary_path, destination)
        return destination
    except Exception as error:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
        raise ArchiveError("support archive export failed") from error


def support_archive_preview(
    data_directory: Path,
    incident_id: str,
) -> JsonObject:
    """Summarize what the selected snapshot can include before export.

    Args:
        data_directory (Path): Recorder data directory.
        incident_id (str): Incident identifier to preview.

    Returns:
        JsonObject: Redacted incident, source availability, counts and opt-in
            warning for raw FDR.
    """
    reader = RecordingReader(data_directory)
    with reader.incident_snapshot(incident_id) as snapshot:
        sources = [redact_object(source) for source in snapshot.sources]
        dropped = sum(
            source.get("dropped", 0)
            for source in snapshot.sources
            if isinstance(source.get("dropped", 0), int)
        )
        event_count = 0
        raw_artifact_count = 0
        for event in snapshot.events:
            event_count += 1
            payload = event.get("payload")
            if isinstance(payload, dict) and isinstance(payload.get("artifact"), str):
                raw_artifact_count += 1
        return {
            "incident": redact_object(snapshot.incident),
            "sources": sources,
            "event_count": event_count,
            "dropped": dropped,
            "raw_fdr_candidate_count": raw_artifact_count,
            "raw_fdr_warning": (
                "Raw FDR may contain sensitive data and is not redacted."
            ),
        }


def open_support_archive(path: Path) -> SupportArchive:
    """Validate archive structure, manifest, bounds and content checksums.

    Args:
        path (Path): ZIP archive to validate.

    Returns:
        SupportArchive: Validated archive view.

    Raises:
        ArchiveError: If the ZIP is malformed, unsafe or unsupported.
    """
    try:
        with zipfile.ZipFile(path, "r") as archive:
            infos = archive.infolist()
            _validate_members(infos)
            names = {info.filename for info in infos}
            if not {"manifest.json", "checksums.sha256", "timeline.jsonl"} <= names:
                raise ArchiveError("required archive members are missing")
            if any(
                archive.getinfo(name).file_size > _MAX_METADATA_BYTES
                for name in ("manifest.json", "checksums.sha256")
            ):
                raise ArchiveError("archive metadata exceeds size limit")
            manifest = json.loads(
                archive.read("manifest.json"), object_pairs_hook=_unique_object
            )
            if (
                not isinstance(manifest, dict)
                or type(manifest.get("schema")) is not int
                or manifest.get("schema") != _ARCHIVE_SCHEMA
            ):
                raise ArchiveError("unsupported or malformed manifest")
            declared = manifest.get("files")
            if not isinstance(declared, list):
                raise ArchiveError("manifest file list is invalid")
            checksum_rows = _parse_checksums(archive.read("checksums.sha256"))
            expected_names: set[str] = set()
            for entry in declared:
                if not isinstance(entry, dict):
                    raise ArchiveError("manifest file entry is invalid")
                name = entry.get("path")
                digest = entry.get("sha256")
                if not isinstance(name, str) or not isinstance(digest, str):
                    raise ArchiveError("manifest checksum entry is invalid")
                _validate_member_name(name)
                if name in expected_names or name not in names:
                    raise ArchiveError("manifest contains duplicate or missing files")
                expected_names.add(name)
                if checksum_rows.get(name) != digest:
                    raise ArchiveError("manifest and checksum list disagree")
                actual = _member_digest(archive, name)
                if actual != digest:
                    raise ArchiveError(f"checksum mismatch for {name}")
            if expected_names != set(checksum_rows):
                raise ArchiveError("checksum list contains unexpected files")
            if names != expected_names | {"manifest.json", "checksums.sha256"}:
                raise ArchiveError("archive contains undeclared members")
            return SupportArchive(path, manifest)
    except ArchiveError:
        raise
    except Exception as error:
        raise ArchiveError("archive validation failed") from error


def _validate_members(infos: list[zipfile.ZipInfo]) -> None:
    """Reject unsafe ZIP entries and excessive declared resource use.

    Args:
        infos (list[zipfile.ZipInfo]): ZIP directory entries.

    Returns:
        None: Raises ArchiveError for rejected structures.
    """
    if len(infos) > _MAX_MEMBERS:
        raise ArchiveError("archive has too many members")
    total_size = 0
    seen: set[str] = set()
    for info in infos:
        _validate_member_name(info.filename)
        if info.filename in seen:
            raise ArchiveError("archive contains duplicate member names")
        seen.add(info.filename)
        mode = info.external_attr >> 16
        file_kind = mode & 0o170000
        if file_kind and file_kind not in {0o100000}:
            raise ArchiveError("non-regular archive members are not allowed")
        if info.file_size > _MAX_MEMBER_BYTES:
            raise ArchiveError("archive member exceeds size limit")
        total_size += info.file_size
        if total_size > _MAX_ARCHIVE_BYTES:
            raise ArchiveError("archive exceeds total size limit")
        if info.file_size and info.compress_size == 0:
            raise ArchiveError("invalid compressed member size")
        if info.compress_size and info.file_size / info.compress_size > _MAX_RATIO:
            raise ArchiveError("archive compression ratio exceeds limit")


def _validate_member_name(name: str) -> None:
    """Ensure a ZIP member name is a normalized relative POSIX path.

    Args:
        name (str): ZIP member path.

    Returns:
        None: Raises ArchiveError when the name is unsafe.
    """
    path = PurePosixPath(name)
    raw_parts = name.split("/")
    if (
        not name or "\\" in name or path.is_absolute()
        or any(part in {"", ".", ".."} for part in raw_parts)
        or ":" in name or "\x00" in name
    ):
        raise ArchiveError("unsafe archive member path")


def _parse_checksums(raw: bytes) -> dict[str, str]:
    """Parse strict SHA-256 checksum rows.

    Args:
        raw (bytes): UTF-8 checksum file contents.

    Returns:
        dict[str, str]: Member path to lowercase SHA-256 mapping.
    """
    try:
        text = raw.decode("ascii")
        rows: dict[str, str] = {}
        for line in text.splitlines():
            digest, separator, name = line.partition("  ")
            if not separator or len(digest) != 64 or any(
                character not in "0123456789abcdef" for character in digest
            ):
                raise ArchiveError("invalid checksum row")
            _validate_member_name(name)
            if name in rows:
                raise ArchiveError("duplicate checksum row")
            rows[name] = digest
        return rows
    except UnicodeDecodeError as error:
        raise ArchiveError("checksum file is not ASCII") from error


def _unique_object(pairs: list[tuple[str, JsonValue]]) -> JsonObject:
    """Reject duplicate keys in parsed archive metadata objects.

    Args:
        pairs (list[tuple[str, JsonValue]]): JSON object key-value pairs.

    Returns:
        JsonObject: Object preserving each unique key.

    Raises:
        ArchiveError: If an object repeats a key.
    """
    result: JsonObject = {}
    for key, value in pairs:
        if key in result:
            raise ArchiveError("archive JSON contains duplicate object keys")
        result[key] = value
    return result


def _member_digest(archive: zipfile.ZipFile, name: str) -> str:
    """Hash a member incrementally while enforcing its runtime size bound.

    Args:
        archive (zipfile.ZipFile): Validated ZIP reader.
        name (str): Member path to hash.

    Returns:
        str: Lowercase SHA-256 digest.
    """
    digest = hashlib.sha256()
    size = 0
    with archive.open(name, "r") as member:
        while chunk := member.read(_HASH_CHUNK_BYTES):
            size += len(chunk)
            if size > _MAX_MEMBER_BYTES:
                raise ArchiveError("member expanded beyond size limit")
            digest.update(chunk)
    return digest.hexdigest()


def _write_hashed(
    archive: zipfile.ZipFile,
    name: str,
    content: bytes,
    hashes: dict[str, str],
) -> None:
    """Write one archive member and retain its integrity digest.

    Args:
        archive (zipfile.ZipFile): Output ZIP writer.
        name (str): Safe member path.
        content (bytes): Member contents.
        hashes (dict[str, str]): Digest mapping to update.

    Returns:
        None: Writes the member to the output archive.
    """
    archive.writestr(name, content)
    hashes[name] = hashlib.sha256(content).hexdigest()


def _make_report(
    incident: JsonObject,
    sources: list[JsonObject],
    event_count: int,
    raw_files: list[str],
    highlights: list[str],
    aircraft: str,
    simulator: str,
    aircraft_version: str,
    include_raw_fdr: bool,
    omitted_raw_count: int,
) -> str:
    """Build a concise diagnostic handoff report.

    Args:
        incident (JsonObject): Redacted incident metadata.
        sources (list[JsonObject]): Redacted source summaries.
        event_count (int): Number of timeline entries.
        raw_files (list[str]): Explicitly included raw artifact paths.
        highlights (list[str]): Bounded warning and anomaly timeline.
        aircraft (str): Observed aircraft identifier, if available.
        simulator (str): Observed simulator identity, if available.
        aircraft_version (str): Installed aircraft version, if available.
        include_raw_fdr (bool): Whether the user opted into raw FDR inclusion.
        omitted_raw_count (int): Referenced raw files not included after opt-in.

    Returns:
        str: Markdown report text.
    """
    source_lines = [
        f"- {source.get('source', 'unknown')}: {source.get('state', 'unknown')}"
        f"; events={source.get('events', 0)}; dropped={source.get('dropped', 0)}"
        f"; collector={source.get('collector_version', 'unknown')}"
        f"; format={source.get('format_version', 'unknown')}"
        for source in sources
    ]
    artifacts = ["- report.md", "- manifest.json", "- checksums.sha256",
                 "- timeline.jsonl"] + [
        f"- {name} (raw, unredacted)" for name in raw_files
    ]
    if not include_raw_fdr:
        artifacts.append("- Raw FDR references excluded by privacy choice")
    elif omitted_raw_count:
        artifacts.append(f"- Raw FDR files omitted: {omitted_raw_count}")
    highlight_lines = highlights or ["No warning or anomaly event was recorded."]
    return "\n".join(
        [
            "# FBW Recorder support report",
            "",
            f"Incident: {incident.get('id', 'unknown')}",
            f"UTC: {incident.get('utc', 'unknown')}",
            f"Description: {incident.get('description', 'not supplied')}",
            f"Aircraft: {aircraft or 'not recorded'}",
            f"Aircraft package version: {aircraft_version or 'not recorded'}",
            f"Simulator: {simulator or 'not recorded'}",
            f"Timeline rows: {event_count}",
            "",
            "## Sources",
            *(source_lines or ["- No source status was recorded."]),
            "",
            "## Warning and anomaly timeline",
            *[f"- {highlight}" for highlight in highlight_lines],
            "",
            "## Included artifacts",
            *artifacts,
            "",
            "Some evidence may be unavailable or incomplete. This archive is "
            "not guaranteed anonymous.",
            "",
        ]
    )


def _add_raw_artifacts(
    archive: zipfile.ZipFile,
    data_directory: Path,
    artifact_paths: list[str],
    hashes: dict[str, str],
    remaining_bytes: int,
) -> list[JsonObject]:
    """Add only confined regular FDR artifact files with explicit opt-in.

    Args:
        archive (zipfile.ZipFile): Output archive.
        data_directory (Path): Recorder data root.
        artifact_paths (list[str]): Artifact paths found in snapshot rows.
        hashes (dict[str, str]): Digest mapping to update.
        remaining_bytes (int): Remaining aggregate expanded data budget.

    Returns:
        list[JsonObject]: Archive paths with their original relative source.
    """
    root = data_directory.resolve()
    added: list[JsonObject] = []
    seen: set[Path] = set()
    for raw_path in artifact_paths:
        try:
            _validate_member_name(raw_path)
        except ArchiveError:
            continue
        relative = PurePosixPath(raw_path)
        if relative.parts[:2] != ("artifacts", "fdr"):
            continue
        lexical_path = root.joinpath(*relative.parts)
        if any(
            path_part.is_symlink()
            for path_part in (lexical_path, *lexical_path.parents)
            if path_part != root
        ):
            continue
        candidate = lexical_path.resolve()
        if candidate in seen or root not in candidate.parents:
            continue
        seen.add(candidate)
        if candidate.suffix.lower() != ".fdr" or not candidate.is_file():
            continue
        size = candidate.stat().st_size
        if size > _MAX_MEMBER_BYTES or size > remaining_bytes:
            continue
        archive_name = f"fdr/raw/{len(added) + 1:04d}.fdr"
        digest = hashlib.sha256()
        with candidate.open("rb") as source, archive.open(archive_name, "w") as target:
            while chunk := source.read(_HASH_CHUNK_BYTES):
                target.write(chunk)
                digest.update(chunk)
        hashes[archive_name] = digest.hexdigest()
        remaining_bytes -= size
        added.append(
            {
                "archive_path": archive_name,
                "source_path": candidate.relative_to(root).as_posix(),
                "sha256": digest.hexdigest(),
            }
        )
    return added
