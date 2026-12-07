# Project: FBW Recorder
# Repository: https://github.com/klusik/fbw_recorder
# File: src/fbw_recorder/controllers/async_worker.py
# Module Type: Controller
# Purpose: Run blocking desktop actions outside the Qt event loop.
# Responsibilities: Dispatch bounded worker-pool jobs and return their results.
# Author: Rudolf Klusal
# License: GPL-3.0-only
"""Qt worker primitives for non-blocking desktop operations."""

from collections.abc import Callable
from typing import TypeVar

from PySide6.QtCore import QObject, QRunnable, Signal

Result = TypeVar("Result")


class WorkerSignals(QObject):
    """Signals emitted when a background action completes."""

    succeeded = Signal(object)
    failed = Signal(str)


class FunctionWorker(QRunnable):
    """Execute one callable on a Qt-managed worker thread.

    Args:
        action (Callable[[], Result]): Blocking action to run.
    """

    def __init__(self, action: Callable[[], Result]) -> None:
        """Create a worker for one action.

        Args:
            action (Callable[[], Result]): Blocking action to run.

        Returns:
            None: Initializes the worker and its completion signals.
        """
        super().__init__()
        self.action = action
        self.signals = WorkerSignals()

    def run(self) -> None:
        """Run the action and publish success or a user-safe failure.

        Returns:
            None: Emits exactly one completion signal.
        """
        try:
            result = self.action()
        except Exception as error:
            self.signals.failed.emit(str(error))
            return
        self.signals.succeeded.emit(result)
