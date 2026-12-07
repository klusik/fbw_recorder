# Project: FBW Recorder
# Repository: https://github.com/klusik/fbw_recorder
# File: tests/unit/collectors/test_simconnect_collector.py
# Module Type: Unit Test
# Purpose: Verify SimConnect collector retry scheduling and state recovery.
# Responsibilities: Cover capped backoff and reconnect after a transient failure.
# Author: Rudolf Klusal
# License: GPL-3.0-only
"""Exercise collector-level reconnect without wall-clock delays."""

from pathlib import Path
from typing import cast

from fbw_recorder.collectors.simconnect import (
    SIMCONNECT_RECONNECT_INITIAL_SECONDS,
    SIMCONNECT_RECONNECT_MAX_SECONDS,
    SimConnectCollector,
)
from fbw_recorder.collectors.simconnect_transport import (
    SimulatorIdentity,
    SimConnectTransport,
    SimConnectTransportError,
)
from fbw_recorder.models.records import CollectorState, JsonObject


class _Clock:
    """Provide manually advanced monotonic time for reconnect fixtures."""

    def __init__(self) -> None:
        """Initialize simulated time at zero seconds.

        Returns:
            None: The fixture begins before the first retry.
        """
        self.now = 0.0

    def read(self) -> float:
        """Return the current simulated time.

        Returns:
            float: Simulated monotonic seconds.
        """
        return self.now


class _RetryTransport:
    """Fail a configured number of opens before exposing one read-only session."""

    def __init__(self, clock: _Clock, failures: int) -> None:
        """Prepare one transport with deterministic connection failures.

        Args:
            clock (_Clock): Fake source of monotonic attempt times.
            failures (int): Number of initial open calls that raise.

        Returns:
            None: Initializes a closed fixture transport.
        """
        self.clock = clock
        self.failures = failures
        self.open_times: list[float] = []
        self.connected = False
        self.identity: SimulatorIdentity | None = None
        self.latest_title = ""
        self.latest_telemetry: tuple[float, ...] | None = None
        self.telemetry_sequence = 0
        self.last_telemetry_monotonic_ns = 0
        self.phase_errors: dict[str, str] = {}
        self.malformed_packets = 0

    def runtime_metadata(self) -> JsonObject:
        """Return a synthetic loaded-runtime record for lifecycle tests.

        Returns:
            JsonObject: Stable provenance evidence independent of simulator state.
        """
        return {
            "loaded": True,
            "origin": "synthetic test fixture",
            "path": "synthetic/SimConnect.dll",
            "architecture": "x64",
            "file_version": "10.0.62651.3",
            "sdk_version": "1.7.3",
            "sha256": "c" * 64,
            "reason": "",
        }

    def open(self) -> None:
        """Record an attempt and recover after the configured transient failures.

        Returns:
            None: A successful attempt opens one identified session.

        Raises:
            SimConnectTransportError: The configured native open failed.
        """
        self.open_times.append(self.clock.now)
        if self.failures:
            self.failures -= 1
            raise SimConnectTransportError("synthetic server unavailable")
        self.connected = True
        self.identity = SimulatorIdentity(
            "KittyHawk", "Microsoft Flight Simulator 2020", "MSFS", 2020,
            "11.0.282174.999", "11.0.62651.3",
        )

    def dispatch_available(self) -> None:
        """Keep the recovered synthetic connection open.

        Returns:
            None: No new native packets were queued.
        """
        return None

    def close(self) -> None:
        """Close the synthetic connection without native side effects.

        Returns:
            None: The fixture returns to disconnected state.
        """
        self.connected = False
        self.identity = None


def _collector(clock: _Clock, transport: _RetryTransport) -> SimConnectCollector:
    """Create one collector with fake time and transport ownership.

    Args:
        clock (_Clock): Fake time used to schedule retries.
        transport (_RetryTransport): Synthetic connection seam.

    Returns:
        SimConnectCollector: Collector that never waits on the wall clock.
    """
    return SimConnectCollector(
        transport=cast(SimConnectTransport, transport),
        clock=clock.read,
    )


def test_collector_reconnects_after_transient_open_failure() -> None:
    """Retry at the bounded deadline and report the recovered simulator.

    Returns:
        None: A transient failure does not permanently disable collection.
    """
    clock = _Clock()
    transport = _RetryTransport(clock, failures=1)
    collector = _collector(clock, transport)

    failed = collector.poll()
    clock.now = SIMCONNECT_RECONNECT_INITIAL_SECONDS / 2.0
    waiting = collector.poll()
    clock.now = SIMCONNECT_RECONNECT_INITIAL_SECONDS
    recovered = collector.poll()

    assert failed.state is CollectorState.DISCONNECTED
    assert waiting.state is CollectorState.DISCONNECTED
    assert len(transport.open_times) == 2
    assert transport.open_times == [0.0, SIMCONNECT_RECONNECT_INITIAL_SECONDS]
    assert recovered.state is CollectorState.RECORDING
    assert transport.identity is not None
    assert transport.identity.generation == 2020


def test_collector_caps_repeated_retry_delay_without_busy_looping() -> None:
    """Keep failed connection attempts on the capped exponential schedule.

    Returns:
        None: The next retry never happens early and delay stops at its cap.
    """
    clock = _Clock()
    transport = _RetryTransport(clock, failures=9)
    collector = _collector(clock, transport)
    expected_times = [0.0, 1.0, 3.0, 7.0, 15.0, 31.0, 61.0, 91.0, 121.0]

    for expected in expected_times:
        clock.now = expected
        report = collector.poll()
        assert report.state is CollectorState.DISCONNECTED

    clock.now = expected_times[-1] + SIMCONNECT_RECONNECT_MAX_SECONDS - 0.01
    collector.poll()
    assert len(transport.open_times) == len(expected_times)
    assert collector._retry_delay == SIMCONNECT_RECONNECT_MAX_SECONDS
    clock.now = expected_times[-1] + SIMCONNECT_RECONNECT_MAX_SECONDS
    collector.poll()
    assert transport.open_times[-1] == clock.now
