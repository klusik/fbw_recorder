# Project: FBW Recorder
# Repository: https://github.com/klusik/fbw_recorder
# File: src/fbw_recorder/infrastructure/redaction.py
# Module Type: Privacy utility
# Purpose: Remove credential values from textual collector diagnostics.
# Responsibilities: Preserve payload shape while sanitizing known secrets.
# Author: Rudolf Klusal
# License: GPL-3.0-only

"""Conservative credential scrubbing for locally persisted text observations."""

import re

from fbw_recorder.models.records import JsonObject, JsonValue

_AUTH_PATTERN = re.compile(
    r"(?i)(authorization\s*[:=]\s*)(?:bearer\s+)?[^\s,;]+"
)
_BEARER_PATTERN = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")
_SECRET_PATTERN = re.compile(
    r"(?i)(\b(?:api[_-]?key|token|password|cookie|secret)\b\s*[:=]\s*)"
    r"[^\s,;]+"
)
_SENSITIVE_KEYS = frozenset(
    {
        "authorization", "api_key", "apikey", "token", "password", "cookie",
        "secret", "set_cookie", "x_api_key", "x_auth_token",
    }
)


def sanitize_diagnostic_payload(payload: JsonObject) -> JsonObject:
    """Scrub known credential values without filtering useful diagnostic fields.

    Args:
        payload (JsonObject): Structured observation payload to preserve.

    Returns:
        JsonObject: A shape-preserving copy with recognized credentials removed.
    """
    return _sanitize_object(payload)


def _sanitize_object(payload: JsonObject) -> JsonObject:
    """Recursively sanitize a JSON object while preserving its keys.

    Args:
        payload (JsonObject): Input object.

    Returns:
        JsonObject: Sanitized object with the original structure retained.
    """
    result: JsonObject = {}
    for key, value in payload.items():
        if _is_sensitive_key(key):
            result[key] = "<redacted>"
        else:
            result[key] = _sanitize_value(value, key)
    return result


def _is_sensitive_key(key: str) -> bool:
    """Recognize common credential field names and HTTP header spellings.

    Args:
        key (str): Original payload field name.

    Returns:
        bool: True when the field name directly identifies a credential.
    """
    normalized = key.casefold().replace("-", "_")
    return normalized in _SENSITIVE_KEYS or normalized.endswith("_token")


def _sanitize_value(value: JsonValue, key: str) -> JsonValue:
    """Sanitize one nested value or text leaf.

    Args:
        value (JsonValue): JSON-compatible observation value.
        key (str): Field name that owns this value.

    Returns:
        JsonValue: Sanitized value preserving non-secret structure.
    """
    if isinstance(value, str):
        if key == "artifact":
            return value
        sanitized = _AUTH_PATTERN.sub(r"\1<redacted>", value)
        sanitized = _BEARER_PATTERN.sub("Bearer <redacted>", sanitized)
        return _SECRET_PATTERN.sub(r"\1<redacted>", sanitized)
    if isinstance(value, dict):
        return _sanitize_object(value)
    if isinstance(value, list):
        return [_sanitize_value(item, key) for item in value]
    return value
