# Project: FBW Recorder
# Repository: https://github.com/klusik/fbw_recorder
# File: src/fbw_recorder/collectors/windows.py
# Module Type: Collector
# Purpose: Read relevant recent Windows Application error events.
# Responsibilities: Run a bounded read-only native event query when available.
# Author: Rudolf Klusal
# License: GPL-3.0-only
"""Read recent Windows Application Error and WER event summaries."""

from datetime import datetime, timezone
import json
import os
import subprocess
import time

from fbw_recorder.models.records import (
    CollectorReport,
    CollectorState,
    Observation,
)

# Purpose: Bound the event query execution time.
# Type: float. Units: seconds. Scope: one Windows collector poll.
# Consumers: WindowsEventCollector.poll. Rationale: Avoid worker stalls.
WINDOWS_EVENT_TIMEOUT_SECONDS = 3.0
# Purpose: Limit Windows event queries to a low background rate.
# Type: float. Units: seconds. Scope: one Windows collector.
# Consumers: WindowsEventCollector.poll. Rationale: Avoid process launch every worker tick.
WINDOWS_EVENT_POLL_INTERVAL_SECONDS = 30.0
# Purpose: Limit serialized event data returned from PowerShell.
# Type: int. Units: characters. Scope: one event report.
# Consumers: WindowsEventCollector.poll. Rationale: Bound diagnostic payloads.
MAX_WINDOWS_EVENT_TEXT = 8192
# Purpose: Bound remembered Windows event identities.
# Type: int. Units: event keys. Scope: one collector lifetime.
# Consumers: WindowsEventCollector.poll. Rationale: Prevent repeated event rows.
MAX_WINDOWS_EVENT_KEYS = 512
# Purpose: Limit raw Windows events read before process-name filtering.
# Type: int. Units: event rows. Scope: one PowerShell query.
# Consumers: WindowsEventCollector.poll. Rationale: Bound event-log work.
MAX_WINDOWS_EVENT_SCAN_ROWS = 200
# Purpose: Limit relevant event rows returned from one query.
# Type: int. Units: event rows. Scope: one PowerShell query.
# Consumers: WindowsEventCollector.poll. Rationale: Bound report and IPC payloads.
MAX_WINDOWS_EVENT_ROWS = 40


class WindowsEventCollector:
    """Query a small window of application error and WER events."""

    source = "windows"

    def __init__(self) -> None:
        """Initialize event query pacing and duplicate suppression.

        Returns:
            None: Starts with no cached event-query result.
        """
        self._last_query = 0.0
        self._last_state = CollectorState.UNAVAILABLE
        self._last_detail = "Windows Event Log has not been queried."
        self._seen_events: set[tuple[str, int, str]] = set()

    def poll(self) -> CollectorReport:
        """Read recent relevant events on Windows, otherwise report unavailable.

        Returns:
            CollectorReport: Bounded event summaries or platform absence.
        """
        if os.name != "nt":
            return CollectorReport(
                self.source,
                CollectorState.UNAVAILABLE,
                "Windows Event Log is available only on Windows.",
            )
        now = time.monotonic()
        if now - self._last_query < WINDOWS_EVENT_POLL_INTERVAL_SECONDS:
            return CollectorReport(self.source, self._last_state, self._last_detail)
        self._last_query = now
        script = (
            "$ErrorActionPreference='Stop'; "
            "Get-WinEvent -FilterHashtable @{LogName='Application'; "
            "Level=2; StartTime=(Get-Date).AddHours(-6)} "
            f"-MaxEvents {MAX_WINDOWS_EVENT_SCAN_ROWS} "
            "| Where-Object {$_.ProviderName -in @('Application Error',"
            "'Windows Error Reporting')} "
            "| Where-Object {$_.Message -match '(?i)FlightSimulator2024?\\.exe|"
            "SimBridge|fbw-recorder'} "
            "| Select-Object -First "
            f"{MAX_WINDOWS_EVENT_ROWS} "
            "| ForEach-Object { [PSCustomObject]@{TimeCreated=$_.TimeCreated; "
            "Id=$_.Id; ProviderName=$_.ProviderName; Message=$_.Message.Substring("
            f"0,[Math]::Min($_.Message.Length,{MAX_WINDOWS_EVENT_TEXT}))}} "
            "| ConvertTo-Json -Compress"
        )
        try:
            result = subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                capture_output=True,
                text=True,
                timeout=WINDOWS_EVENT_TIMEOUT_SECONDS,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            return self._report(
                CollectorState.DEGRADED,
                f"Event query unavailable: {type(error).__name__}.",
            )
        if result.returncode != 0:
            return self._report(
                CollectorState.DEGRADED,
                "Windows event query returned an error.",
            )
        try:
            decoded = json.loads(result.stdout or "[]")
        except json.JSONDecodeError:
            return self._report(
                CollectorState.DEGRADED,
                "Windows event query returned invalid JSON.",
            )
        rows = decoded if isinstance(decoded, list) else [decoded]
        observations: list[Observation] = []
        for row in rows[:MAX_WINDOWS_EVENT_ROWS]:
            if not isinstance(row, dict):
                continue
            event_time = str(row.get("TimeCreated", ""))[:64]
            raw_event_id = row.get("Id", 0)
            if not isinstance(raw_event_id, int):
                continue
            event_id = raw_event_id
            message = str(row.get("Message", ""))[:MAX_WINDOWS_EVENT_TEXT]
            key = (event_time, event_id, message[:256])
            if key in self._seen_events:
                continue
            self._seen_events.add(key)
            while len(self._seen_events) > MAX_WINDOWS_EVENT_KEYS:
                self._seen_events.pop()
            observations.append(
                Observation(
                    self.source,
                    "application_error_event",
                    {
                        "time": event_time,
                        "event_id": event_id,
                        "provider": str(row.get("ProviderName", ""))[:100],
                        "message": message,
                    },
                    severity="error",
                    observed_utc=datetime.now(timezone.utc).isoformat(),
                    observed_monotonic_ns=time.monotonic_ns(),
                )
            )
        return self._report(
            CollectorState.RECORDING,
            f"Read {len(observations)} new recent application error events.",
            tuple(observations),
        )

    def _report(
        self,
        state: CollectorState,
        detail: str,
        observations: tuple[Observation, ...] = (),
    ) -> CollectorReport:
        """Cache source status and return the current batch.

        Args:
            state (CollectorState): Latest event source state.
            detail (str): Human-readable source status.
            observations (tuple[Observation, ...]): Fresh events from this query.

        Returns:
            CollectorReport: Current status with only newly seen events.
        """
        self._last_state = state
        self._last_detail = detail
        return CollectorReport(self.source, state, detail, observations)

    def close(self) -> None:
        """Perform no cleanup because event queries are short-lived.

        Returns:
            None: The subprocess has already exited.
        """
        self._seen_events.clear()
