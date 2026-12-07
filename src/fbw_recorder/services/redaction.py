# Project: FBW Recorder
# Repository: https://github.com/klusik/fbw_recorder
# File: src/fbw_recorder/services/redaction.py
# Module Type: Service
# Purpose: Apply privacy-safe transformations to support archive content.
# Responsibilities: Structured field allowlisting and sensitive text removal.
# Author: Rudolf Klusal
# License: GPL-3.0-only

"""Conservative redaction helpers for locally generated support archives."""

import re
from pathlib import PurePosixPath

from fbw_recorder.infrastructure.redaction import sanitize_diagnostic_payload
from fbw_recorder.models.records import JsonObject, JsonValue


_SAFE_FIELDS: frozenset[str] = frozenset(
    {
        "id", "schema", "session_id", "source", "sequence", "utc",
        "monotonic_ns", "sim_time", "kind", "severity", "quality",
        "aircraft", "simulator", "title", "version", "state", "detail",
        "events", "dropped", "last_utc", "collector_version",
        "format_version", "description", "window_start", "window_end",
        "sentry_id", "reason", "artifact", "complete", "availability",
        "payload", "role", "pid", "created", "cpu_percent",
        "working_set_bytes", "private_bytes", "thread_count", "variable",
        "value", "unit", "latitude", "longitude", "altitude",
        "airspeed", "heading", "vertical_speed", "target", "instrument",
        "response_ms", "timeout_seconds", "build", "channel",
        "package_name", "active_aircraft",
    }
)
_REDACT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"[A-Za-z]:\\Users\\[^\\\s]+", re.IGNORECASE),
    re.compile(r"/home/[^/\s]+"),
    re.compile(r"/Users/[^/\s]+"),
    re.compile(r"\b[A-Z]:\\(?:[^\\\s]+\\)+[^\\\s]*", re.IGNORECASE),
    re.compile(r"(?<!:)\B/(?:[^/\s]+/)+[^/\s,;]+"),
    re.compile(
        r"\b(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}"
        r"(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\b"
    ),
)


def redact_text(value: str) -> str:
    """Remove common credentials and personal path components from text.

    Args:
        value (str): Text to sanitize.

    Returns:
        str: Sanitized text with detected sensitive values replaced.
    """
    sanitized_payload = sanitize_diagnostic_payload({"text": value})
    sanitized_value = sanitized_payload["text"]
    sanitized = sanitized_value if isinstance(sanitized_value, str) else value
    for pattern in _REDACT_PATTERNS:
        sanitized = pattern.sub(
            lambda match: (
                match.group(1) + "<redacted>"
                if match.lastindex
                else "<redacted>"
            ),
            sanitized,
            )
    return sanitized


def redact_object(value: JsonObject) -> JsonObject:
    """Copy a structured object, retaining only explicitly safe fields.

    Nested objects are filtered recursively and strings are sanitized. Lists
    are bounded by their source archive/member limits and filtered per item.

    Args:
        value (JsonObject): Structured data to sanitize.

    Returns:
        JsonObject: A privacy-reduced object safe for default export.
    """
    result: JsonObject = {}
    for key, item in value.items():
        if key not in _SAFE_FIELDS:
            continue
        if key == "artifact":
            if _safe_artifact_reference(item):
                result[key] = item
            continue
        sanitized = _redact_value(item)
        result[key] = sanitized
    return result


def _safe_artifact_reference(value: JsonValue) -> bool:
    """Accept only the recorder's relative FDR cache reference format.

    Args:
        value (JsonValue): Candidate persisted artifact reference.

    Returns:
        bool: True when the value is a normalized relative FDR cache path.
    """
    if not isinstance(value, str) or "\\" in value or ":" in value:
        return False
    parts = PurePosixPath(value).parts
    return (
        len(parts) >= 3
        and parts[:2] == ("artifacts", "fdr")
        and all(part not in {"", ".", ".."} for part in value.split("/"))
    )


def _redact_value(value: JsonValue) -> JsonValue:
    """Sanitize one JSON-compatible value recursively.

    Args:
        value (JsonValue): Value to sanitize.

    Returns:
        JsonValue: Sanitized JSON-compatible value.
    """
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        return redact_object(value)
    if isinstance(value, list):
        return [_redact_value(item) for item in value]
    return value
