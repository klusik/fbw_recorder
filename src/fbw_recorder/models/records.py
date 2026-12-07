# Project: FBW Recorder
# Repository: https://github.com/klusik/fbw_recorder
# File: src/fbw_recorder/models/records.py
# Module Type: Domain model
# Purpose: Define collector observations and lifecycle state.
# Responsibilities: Share typed, JSON-compatible data across recorder owners.
# Author: Rudolf Klusal
# License: GPL-3.0-only

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

type JsonValue = (
    None | bool | int | float | str | list[JsonValue] | dict[str, JsonValue]
)
type JsonObject = dict[str, JsonValue]


class CollectorState(StrEnum):
    """Describe the health of an individual collector."""

    DISCONNECTED = "disconnected"
    CONNECTING = "connecting"
    RECORDING = "recording"
    DEGRADED = "degraded"
    UNAVAILABLE = "unavailable"
    STOPPED = "stopped"


@dataclass(frozen=True, slots=True)
class Observation:
    """Hold one observed event and its source-specific JSON payload.

    The recorder may assign UTC and monotonic time on admission when the
    collector supplies neither. Simulator time is optional and may jump.
    """

    source: str
    kind: str
    payload: JsonObject
    severity: str = "info"
    quality: str = "observed"
    sim_time: float | None = None
    observed_utc: str | None = None
    observed_monotonic_ns: int | None = None


@dataclass(frozen=True, slots=True)
class CollectorReport:
    """Return bounded observations and newly dropped samples from one poll."""

    source: str
    state: CollectorState
    detail: str
    observations: tuple[Observation, ...] = ()
    dropped: int = 0


class Collector(Protocol):
    """Expose the collector's single-owner polling and shutdown operations."""

    source: str

    def poll(self) -> CollectorReport:
        """Read a bounded batch from the enabled source.

        Returns:
            CollectorReport: Source status, fresh events and newly lost count.
        """
        ...

    def close(self) -> None:
        """Release resources on the collector's owner thread.

        Returns:
            None: The owner has released its resources or reported a failure.
        """
        ...
