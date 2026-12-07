# Project: FBW Recorder
# Repository: https://github.com/klusik/fbw_recorder
# File: src/fbw_recorder/collectors/performance.py
# Module Type: Collector
# Purpose: Observe simulator and recorder process resource use.
# Responsibilities: Sample process and host metrics without changing state.
# Author: Rudolf Klusal
# License: GPL-3.0-only
"""Read-only process and system performance measurements."""

from datetime import datetime, timezone
import os
from pathlib import Path
import time

import psutil

from fbw_recorder.models.records import (
    CollectorReport,
    CollectorState,
    Observation,
)

# Purpose: Bound time spent enumerating processes during one sample.
# Type: float. Units: seconds. Scope: performance collector.
# Consumers: PerformanceCollector.poll. Rationale: Avoid stalling the worker.
PROCESS_SCAN_INTERVAL_SECONDS = 1.0


class PerformanceCollector:
    """Sample process metrics for MSFS and this recorder process."""

    source = "performance"

    def __init__(self, data_directory: Path) -> None:
        """Initialize process handles and the sample timestamp.

        Args:
            data_directory (Path): Filesystem whose available space is monitored.

        Returns:
            None: Prepares a fresh collector.
        """
        self._data_directory = data_directory
        self._own_process = psutil.Process(os.getpid())
        self._simulator_process: psutil.Process | None = None
        self._last_scan = 0.0
        self._reported_simulator_identity: tuple[int, float] | None = None
        self._has_reported_simulator = False

    def poll(self) -> CollectorReport:
        """Return current process metrics, or a degraded report on OS errors.

        Returns:
            CollectorReport: One bounded snapshot of process metrics.
        """
        try:
            now = time.monotonic()
            if now - self._last_scan >= PROCESS_SCAN_INTERVAL_SECONDS:
                self._simulator_process = self._find_simulator()
                self._last_scan = now
            observations = [self._observe_process("recorder", self._own_process)]
            observations.append(self._observe_host())
            simulator = self._simulator_process
            active_simulator = simulator is not None and simulator.is_running()
            simulator_identity: tuple[int, float] | None = None
            if active_simulator and simulator is not None:
                simulator_identity = (simulator.pid, simulator.create_time())
                observations.append(
                    self._observe_process("simulator", simulator)
                )
            if (
                not self._has_reported_simulator
                or simulator_identity != self._reported_simulator_identity
            ):
                simulator_payload: dict[str, int | float | None] = {
                    "pid": simulator_identity[0] if simulator_identity else None,
                }
                if simulator_identity is not None:
                    simulator_payload["created"] = simulator_identity[1]
                observations.append(
                    Observation(
                        self.source,
                        "simulator_process",
                        simulator_payload,
                    )
                )
                self._reported_simulator_identity = simulator_identity
                self._has_reported_simulator = True
            return CollectorReport(
                self.source,
                CollectorState.RECORDING,
                "Process metrics sampled with psutil.",
                tuple(observations),
            )
        except (psutil.Error, OSError) as error:
            return CollectorReport(
                self.source,
                CollectorState.DEGRADED,
                f"Process metrics unavailable: {type(error).__name__}.",
            )

    def _find_simulator(self) -> psutil.Process | None:
        """Find a running MSFS process by its executable name.

        Returns:
            psutil.Process | None: First matching process, if accessible.
        """
        for process in psutil.process_iter(["name"]):
            name = (process.info.get("name") or "").casefold()
            if name in {
                "flightsimulator.exe",
                "flightsimulator2024.exe",
                "flight simulator.exe",
            }:
                return process
        return None

    def _observe_process(
        self,
        role: str,
        process: psutil.Process,
    ) -> Observation:
        """Create a resource observation for a process.

        Args:
            role (str): Either recorder or simulator.
            process (psutil.Process): Process to sample.

        Returns:
            Observation: JSON-safe process resource sample.
        """
        memory = process.memory_info()
        created = process.create_time()
        payload = {
            "role": role,
            "pid": process.pid,
            "created": created,
            "cpu_percent": process.cpu_percent(
                interval=None
            ),
            "working_set_bytes": memory.rss,
            "private_bytes": getattr(memory, "private", None),
            "thread_count": process.num_threads(),
            "handle_count": self._handle_count(process),
            "io_read_bytes": self._io_value(process, "read_bytes"),
            "io_write_bytes": self._io_value(process, "write_bytes"),
        }
        return Observation(
            self.source,
            "process_performance",
            payload,
            observed_utc=datetime.now(timezone.utc).isoformat(),
            observed_monotonic_ns=time.monotonic_ns(),
        )

    def _handle_count(self, process: psutil.Process) -> int | None:
        """Return the supported process handle count.

        Args:
            process (psutil.Process): Process to inspect.

        Returns:
            int | None: Handle count, or None when unsupported/unavailable.
        """
        try:
            return process.num_handles()
        except (AttributeError, NotImplementedError, psutil.Error):
            return None

    def _io_value(self, process: psutil.Process, field: str) -> int | None:
        """Return one cumulative process I/O counter when supported.

        Args:
            process (psutil.Process): Process to inspect.
            field (str): Read or write byte counter field name.

        Returns:
            int | None: Counter value, or None when unavailable.
        """
        try:
            counters = process.io_counters()
            value = getattr(counters, field, None)
            return value if isinstance(value, int) else None
        except (AttributeError, NotImplementedError, psutil.Error):
            return None

    def _observe_host(self) -> Observation:
        """Sample system memory and free space at the recorder data root.

        Returns:
            Observation: Host RAM and recorder-volume capacity sample.
        """
        memory = psutil.virtual_memory()
        disk = psutil.disk_usage(str(self._data_directory))
        return Observation(
            self.source,
            "host_resources",
            {
                "memory_total_bytes": memory.total,
                "memory_available_bytes": memory.available,
                "memory_percent": memory.percent,
                "disk_total_bytes": disk.total,
                "disk_free_bytes": disk.free,
            },
            observed_utc=datetime.now(timezone.utc).isoformat(),
            observed_monotonic_ns=time.monotonic_ns(),
        )

    def close(self) -> None:
        """Release cached process references.

        Returns:
            None: Drops handles held by this collector.
        """
        self._simulator_process = None
