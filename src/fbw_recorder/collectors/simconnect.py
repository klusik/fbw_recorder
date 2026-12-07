# Project: FBW Recorder
# Repository: https://github.com/klusik/fbw_recorder
# File: src/fbw_recorder/collectors/simconnect.py
# Module Type: Collector
# Purpose: Integrate the read-only SimConnect transport with recorder reports.
# Responsibilities: Report runtime provenance, identity, telemetry, and reconnect state.
# Author: Rudolf Klusal
# License: GPL-3.0-only
"""Collect actual read-only SimConnect runtime and simulator observations."""

import math
from pathlib import Path
import time
from collections.abc import Callable

from fbw_recorder.collectors.simconnect_transport import (
    SIMCONNECT_STANDARD_VARIABLES,
    SimConnectTransport,
    SimConnectTransportError,
)
from fbw_recorder.models.records import (
    CollectorReport,
    CollectorState,
    JsonObject,
    Observation,
)

# Purpose: Delay an unavailable server before retrying its native handle.
# Type: float. Units: seconds. Scope: first failed connect.
# Consumers: SimConnectCollector.poll. Rationale: Avoid retrying every worker tick.
SIMCONNECT_RECONNECT_INITIAL_SECONDS = 1.0
# Purpose: Bound the longest wait between disconnected retries.
# Type: float. Units: seconds. Scope: repeated failed connections.
# Consumers: SimConnectCollector._schedule_retry. Rationale: Keep recovery periodic.
SIMCONNECT_RECONNECT_MAX_SECONDS = 30.0


class SimConnectCollector:
    """Poll a single read-only SimConnect owner on the worker thread."""

    source = "simconnect"

    def __init__(
        self,
        library_path: Path | None = None,
        transport: SimConnectTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Create an unloaded transport with stable reconnect state.

        Args:
            library_path (Path | None): Optional explicit SDK DLL selection.
            transport (SimConnectTransport | None): Injectable transport owner.
            clock (Callable[[], float]): Monotonic clock for reconnect deadlines.

        Returns:
            None: No DLL is loaded until the first poll.
        """
        self._transport = transport or SimConnectTransport(library_path)
        self._clock = clock
        self._retry_at = 0.0
        self._retry_delay = SIMCONNECT_RECONNECT_INITIAL_SECONDS
        self._runtime_fingerprint: tuple[object, ...] | None = None
        self._reported_identity: tuple[str, str, str] | None = None
        self._reported_telemetry_sequence = 0
        self._reported_health: tuple[int, tuple[tuple[str, str], ...]] | None = None
        self._closed = False
        self._detail = "SimConnect runtime has not been loaded."

    def poll(self) -> CollectorReport:
        """Attempt connection, then drain a bounded batch of real observations.

        Returns:
            CollectorReport: Runtime provenance and fresh native SDK events.
        """
        if self._closed:
            return CollectorReport(
                self.source,
                CollectorState.STOPPED,
                "SimConnect collector is closed.",
            )

        observations = list(self._runtime_observation())
        state = CollectorState.DISCONNECTED
        if not self._transport.connected:
            if self._clock() < self._retry_at:
                state = self._unavailable_state()
                return CollectorReport(
                    self.source, state, self._detail, tuple(observations)
                )
            try:
                self._transport.open()
                self._reported_telemetry_sequence = 0
                self._retry_delay = SIMCONNECT_RECONNECT_INITIAL_SECONDS
                self._retry_at = 0.0
                self._detail = "SimConnect OPEN identity validated; read requests registered."
            except SimConnectTransportError as error:
                self._detail = str(error)
                self._schedule_retry()
                observations.extend(self._runtime_observation())
                return CollectorReport(
                    self.source,
                    self._unavailable_state(),
                    self._detail,
                    tuple(observations),
                )

        try:
            self._transport.dispatch_available()
        except SimConnectTransportError as error:
            self._detail = str(error)
            try:
                self._transport.close()
            except SimConnectTransportError as close_error:
                self._detail = f"{self._detail} Close pending: {close_error}"
            self._schedule_retry()
            observations.extend(self._runtime_observation())
            return CollectorReport(
                self.source,
                CollectorState.DISCONNECTED,
                self._detail,
                tuple(observations),
            )

        observations.extend(self._runtime_observation())
        observations.extend(self._observations())
        identity = self._transport.identity
        phase_errors = self._transport.phase_errors
        malformed = self._transport.malformed_packets
        health_signature = (malformed, tuple(sorted(phase_errors.items())))
        if (malformed or phase_errors) and health_signature != self._reported_health:
            observations.append(
                Observation(
                    self.source,
                    "simconnect_transport_health",
                    {
                        "malformed_packets": malformed,
                        "phase_errors": dict(phase_errors),
                    },
                    severity="warning",
                    quality="degraded",
                    observed_monotonic_ns=time.monotonic_ns(),
                )
            )
            self._reported_health = health_signature
        if identity is not None and self._transport.connected:
            if malformed or phase_errors:
                state = CollectorState.DEGRADED
                self._detail = (
                    "SimConnect connection is open with malformed packet or SDK phase evidence."
                )
            else:
                state = CollectorState.RECORDING
                self._detail = "Read-only SimConnect connection is open; no freeze inference is made from silence."
        else:
            state = CollectorState.CONNECTING
        return CollectorReport(self.source, state, self._detail, tuple(observations))

    def _runtime_observation(self) -> tuple[Observation, ...]:
        """Report actual DLL load metadata once for each metadata change.

        Returns:
            tuple[Observation, ...]: Empty or one safe runtime evidence event.
        """
        metadata = self._transport.runtime_metadata()
        fingerprint = tuple(
            metadata.get(key, "")
            for key in (
                "loaded", "origin", "path", "architecture", "file_version",
                "sdk_version", "sha256", "reason",
            )
        )
        if fingerprint == self._runtime_fingerprint:
            return ()
        self._runtime_fingerprint = fingerprint
        quality = "observed" if metadata.get("loaded") else "unavailable"
        return (
            Observation(
                self.source,
                "simconnect_runtime",
                dict(metadata),
                quality=quality,
                observed_monotonic_ns=time.monotonic_ns(),
            ),
        )

    def _observations(self) -> tuple[Observation, ...]:
        """Build identity and telemetry only from validated SDK packets.

        Returns:
            tuple[Observation, ...]: Newly observed simulator events.
        """
        result: list[Observation] = []
        identity = self._transport.identity
        title = self._transport.latest_title
        if identity is not None and title:
            key = (identity.server_name, title, identity.application_version)
            if key != self._reported_identity:
                folded = title.casefold()
                aircraft = ""
                if "a380x" in folded or ("flybywire" in folded and "a380" in folded):
                    aircraft = "A380X"
                if "a32nx" in folded or ("flybywire" in folded and "a320" in folded):
                    aircraft = "A32NX"
                result.append(
                    Observation(
                        self.source,
                        "simconnect_identity",
                        {
                            "aircraft": aircraft,
                            "title": title,
                            "version": identity.application_version,
                            "simulator": identity.simulator_name,
                            "server_name": identity.server_name,
                            "simconnect_version": identity.simconnect_version,
                        },
                        observed_monotonic_ns=time.monotonic_ns(),
                    )
                )
                self._reported_identity = key

        sequence = self._transport.telemetry_sequence
        values = self._transport.latest_telemetry
        if values is not None and sequence != self._reported_telemetry_sequence:
            names = tuple(name.decode("ascii") for name, _unit in SIMCONNECT_STANDARD_VARIABLES)
            payload: JsonObject = {}
            invalid: list[str] = []
            for name, value in zip(names, values, strict=True):
                if math.isfinite(value):
                    payload[name] = value
                else:
                    payload[name] = None
                    invalid.append(name)
            payload["invalid_fields"] = invalid
            simulation_time = values[-1]
            result.append(
                Observation(
                    self.source,
                    "simconnect_telemetry",
                    payload,
                    quality="invalid" if invalid else "observed",
                    sim_time=simulation_time if math.isfinite(simulation_time) else None,
                observed_monotonic_ns=self._transport.last_telemetry_monotonic_ns,
                )
            )
            self._reported_telemetry_sequence = sequence
        return tuple(result)

    def _schedule_retry(self) -> None:
        """Set capped exponential backoff after an unsuccessful connection.

        Returns:
            None: Updates this collector's next native-open deadline.
        """
        self._retry_at = self._clock() + self._retry_delay
        self._retry_delay = min(
            self._retry_delay * 2.0,
            SIMCONNECT_RECONNECT_MAX_SECONDS,
        )

    def _unavailable_state(self) -> CollectorState:
        """Choose disconnected or unavailable from actual loader evidence.

        Returns:
            CollectorState: UNAVAILABLE if runtime cannot load, otherwise disconnected.
        """
        if self._transport.runtime_metadata().get("loaded"):
            return CollectorState.DISCONNECTED
        return CollectorState.UNAVAILABLE

    def close(self) -> None:
        """Close the native handle on its serial owner thread.

        Returns:
            None: Marks this collector stopped after a confirmed close.

        Raises:
            SimConnectTransportError: The native SDK did not confirm release.
        """
        self._transport.close()
        self._closed = True
