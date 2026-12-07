# Project: FBW Recorder
# Repository: https://github.com/klusik/fbw_recorder
# File: tests/integration/test_worker_queue.py
# Module Type: Recorder integration test
# Purpose: Verify bounded queue admission and exact overflow accounting.
# Responsibilities: Exercise the production collector owner under backpressure.
# Author: Rudolf Klusal
# License: GPL-3.0-only

from pathlib import Path
from threading import Event

from fbw_recorder.infrastructure.settings import RecorderSettings
from fbw_recorder.models.records import CollectorReport, CollectorState, Observation
from fbw_recorder.services.worker import REPORT_QUEUE_CAPACITY, WorkerServer


class SingleReportCollector:
    """Supply one deterministic sample batch and then stop its owner."""

    source = "performance"

    def __init__(self) -> None:
        """Create a collector with a test-controlled stop event.

        Returns:
            None: One poll will observe the event once the worker binds it.
        """
        self.stop_event = Event()

    def poll(self) -> CollectorReport:
        """Return multiple samples and one loss already reported upstream.

        Returns:
            CollectorReport: Two samples and one already missing observation.
        """
        self.stop_event.set()
        return CollectorReport(
            self.source, CollectorState.RECORDING, "Fixture",
            (
                Observation(self.source, "test_metric", {"sample": 1}),
                Observation(self.source, "test_metric", {"sample": 2}),
            ),
            dropped=1,
        )

    def close(self) -> None:
        """Release the synthetic resource after the worker stops polling.

        Returns:
            None: The in-memory source leaves no owned resource.
        """


def test_full_queue_accounts_for_all_missed_observations(tmp_path: Path) -> None:
    """Hold the writer while the producer completes a multi-observation poll.

    Args:
        tmp_path (Path): Isolated recorder profile for the test.

    Returns:
        None: Queue depth stays fixed and both kinds of losses are counted.
    """
    collector = SingleReportCollector()
    worker = WorkerServer(tmp_path, [collector], RecorderSettings())
    collector.stop_event = worker.stop_event
    pending = CollectorReport(collector.source, CollectorState.RECORDING, "Queued")
    try:
        for _ in range(REPORT_QUEUE_CAPACITY):
            worker.reports.put_nowait((collector.source, pending))
        worker._own_collector(collector)
        assert worker.reports.qsize() == REPORT_QUEUE_CAPACITY
        assert worker.report_drops[collector.source] == 3
    finally:
        worker.storage.close()
