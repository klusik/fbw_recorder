# Project: FBW Recorder
# Repository: https://github.com/klusik/fbw_recorder
# File: src/fbw_recorder/collectors/coherent.py
# Module Type: Collector
# Purpose: Observe availability of the opt-in local Coherent debugger socket.
# Responsibilities: Make a bounded loopback-only TCP availability probe.
# Author: Rudolf Klusal
# License: GPL-3.0-only
"""Perform a loopback-only Coherent debugger endpoint availability check."""

from datetime import datetime, timezone
import socket
import time

from fbw_recorder.models.records import (
    CollectorReport,
    CollectorState,
    Observation,
)

# Purpose: Bound the loopback socket connect attempt.
# Type: float. Units: seconds. Scope: one Coherent poll.
# Consumers: CoherentCollector.poll. Rationale: Keep this optional probe brief.
COHERENT_CONNECT_TIMEOUT_SECONDS = 0.25
# Purpose: Identify the documented local Coherent debugger port.
# Type: int. Units: TCP port. Scope: loopback-only endpoint.
# Consumers: CoherentCollector.poll. Rationale: The MSFS docs use localhost:19999.
COHERENT_DEBUGGER_PORT = 19999


class CoherentCollector:
    """Report TCP availability without assuming DevTools compatibility."""

    source = "coherent"

    def poll(self) -> CollectorReport:
        """Attempt one bounded TCP connect to the local debugger port.

        Returns:
            CollectorReport: Endpoint availability, never an EFB liveness claim.
        """
        available = False
        try:
            with socket.create_connection(
                ("127.0.0.1", COHERENT_DEBUGGER_PORT),
                timeout=COHERENT_CONNECT_TIMEOUT_SECONDS,
            ):
                available = True
        except OSError:
            available = False
        observation = Observation(
            self.source,
            "coherent_endpoint_availability",
            {
                "available": available,
                "host": "127.0.0.1",
                "port": COHERENT_DEBUGGER_PORT,
                "protocol_features_verified": [],
                "efb_liveness_confirmed": False,
            },
            quality="observed",
            observed_utc=datetime.now(timezone.utc).isoformat(),
            observed_monotonic_ns=time.monotonic_ns(),
        )
        return CollectorReport(
            self.source,
            CollectorState.DEGRADED if available else CollectorState.UNAVAILABLE,
            (
                "TCP endpoint responds; instrument discovery and liveness "
                "remain unverified."
                if available
                else "Local debugger endpoint is unavailable."
            ),
            (observation,),
        )

    def close(self) -> None:
        """Perform no cleanup because each probe closes its socket.

        Returns:
            None: No connection remains open.
        """
        return None
