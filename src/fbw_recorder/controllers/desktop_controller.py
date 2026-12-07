# Project: FBW Recorder
# Repository: https://github.com/klusik/fbw_recorder
# File: src/fbw_recorder/controllers/desktop_controller.py
# Module Type: Controller
# Purpose: Coordinate desktop actions with the recorder worker.
# Responsibilities: Dispatch IPC and offline actions without blocking Qt.
# Author: Rudolf Klusal
# License: GPL-3.0-only
"""Application controller for recorder status, events and user workflows."""

from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtCore import QObject, QThreadPool, QTimer, Signal

from fbw_recorder.controllers.async_worker import FunctionWorker
from fbw_recorder.infrastructure.settings import (
    RecorderSettings,
    load_settings,
    save_settings,
)
from fbw_recorder.analysis.fdr import analyze_csv, convert_fdr
from fbw_recorder.services.archive import (
    export_recorded_incident,
    open_support_archive,
    support_archive_preview,
)
from fbw_recorder.services.client import RecorderClient

JsonMap = dict[str, object]
# Type: int; Units: milliseconds; Scope: desktop status polling.
# Consumers: DesktopController timer. Rationale: Avoid frame-rate polling.
REFRESH_INTERVAL_MS = 2_000
# Type: int; Units: event rows; Scope: live desktop timeline cache.
# Consumers: DesktopController._events_loaded. Rationale: Bound memory.
EVENT_CACHE_LIMIT = 500


class DesktopController(QObject):
    """Dispatch recorder, archive and settings work to Qt workers.

    Args:
        data_directory (Path): Local recorder data directory.
        client (RecorderClient): GUI-independent local IPC client.
        parent (QObject | None): Optional Qt owner.
    """

    status_changed = Signal(object)
    events_changed = Signal(object)
    incidents_changed = Signal(object)
    settings_changed = Signal(object)
    analysis_changed = Signal(object)
    export_preview_ready = Signal(object)
    archive_import_ready = Signal(object)
    operation_finished = Signal(str)
    operation_failed = Signal(str)
    stopped = Signal()

    def __init__(self, data_directory: Path, client: RecorderClient,
                 parent: QObject | None = None) -> None:
        """Initialize asynchronous application coordination.

        Args:
            data_directory (Path): Local recorder data directory.
            client (RecorderClient): Local IPC client.
            parent (QObject | None): Optional Qt owner.

        Returns:
            None: Creates the worker pool and refresh timer.
        """
        super().__init__(parent)
        self.data_directory = data_directory
        self.client = client
        self.pool = QThreadPool.globalInstance()
        self._selected_incident_id: str | None = None
        self._events_after_id = 0
        self._event_cache: list[JsonMap] = []
        self._settings: RecorderSettings | None = None
        self.timer = QTimer(self)
        self.timer.setInterval(REFRESH_INTERVAL_MS)
        self.timer.timeout.connect(self.refresh)
        self.timer.start()
        self.refresh()
        self._submit(lambda: load_settings(self.data_directory), self._settings_loaded)

    def _submit(self, action: Callable[[], object],
                succeeded: Callable[[object], None] | None = None) -> None:
        """Schedule an action and route completion signals to the GUI thread.

        Args:
            action (Callable[[], object]): Blocking operation to dispatch.
            succeeded (Callable[[object], None] | None): Optional result handler.

        Returns:
            None: Queues work in the shared Qt pool.
        """
        worker = FunctionWorker(action)
        if succeeded is not None:
            worker.signals.succeeded.connect(succeeded)
        worker.signals.failed.connect(self.operation_failed)
        self.pool.start(worker)

    def _settings_loaded(self, value: object) -> None:
        """Store loaded settings and notify the preferences view.

        Args:
            value (object): Settings object returned by the worker.

        Returns:
            None: Updates controller state and emits the settings value.
        """
        if isinstance(value, RecorderSettings):
            self._settings = value
            self.settings_changed.emit(value)

    def refresh(self) -> None:
        """Fetch bounded status, recent timeline rows and incidents.

        Returns:
            None: Schedules independent IPC requests.
        """
        self._submit(lambda: self.client.request("status"), self.status_changed.emit)
        self._submit(
            lambda: self.client.request(
                "events", after_id=self._events_after_id, limit=EVENT_CACHE_LIMIT
            ),
            self._events_loaded,
        )
        self._submit(lambda: self.client.request("incidents"), self._incidents_loaded)

    def _incidents_loaded(self, value: object) -> None:
        """Publish incident rows and retain their stable selection.

        Args:
            value (object): Incident response from IPC.

        Returns:
            None: Emits the response for incident presentation.
        """
        self.incidents_changed.emit(value)

    def _events_loaded(self, value: object) -> None:
        """Append new IPC pages to the bounded live timeline cache.

        Args:
            value (object): Paginated event response from IPC.

        Returns:
            None: Advances the exclusive cursor and publishes cached events.
        """
        if not isinstance(value, dict):
            return
        rows = value.get("events", [])
        if isinstance(rows, list):
            for row in rows:
                if not isinstance(row, dict):
                    continue
                event_id = row.get("id")
                if isinstance(event_id, int) and event_id <= self._events_after_id:
                    continue
                self._event_cache.append(row)
                if isinstance(event_id, int):
                    self._events_after_id = max(self._events_after_id, event_id)
        self._event_cache = self._event_cache[-EVENT_CACHE_LIMIT:]
        self.events_changed.emit({
            "events": list(self._event_cache),
            "last_id": self._events_after_id,
        })

    def start_recording(self) -> None:
        """Explicitly launch the worker and retrieve its current status.

        Returns:
            None: Schedules worker launch outside the UI thread.
        """
        def start() -> JsonMap:
            """Launch or reconnect to the worker, then read status.

            Returns:
                JsonMap: Current worker status after connection.
            """
            self.client.ensure_running()
            return self.client.request("status")

        self._submit(start, self._started)

    def _started(self, result: object) -> None:
        """Publish state after an explicit start or reconnect.

        Args:
            result (object): Status response from IPC.

        Returns:
            None: Emits status and a completion message.
        """
        self.status_changed.emit(result)
        self.operation_finished.emit("Recorder connection established")

    def stop_recording(self) -> None:
        """Request a graceful recorder stop in the worker thread.

        Returns:
            None: Schedules the stop command asynchronously.
        """
        self._request_stop(refresh_after_stop=True)

    def stop_for_exit(self) -> None:
        """Stop the worker without queuing UI refreshes during application exit.

        Returns:
            None: Schedules the stop command asynchronously.
        """
        self._request_stop(refresh_after_stop=False)

    def _request_stop(self, refresh_after_stop: bool) -> None:
        """Queue a worker stop and carry the post-stop view policy.

        Args:
            refresh_after_stop (bool): Whether the open desktop should refresh.

        Returns:
            None: Queues the worker request.
        """
        def action() -> JsonMap:
            """Send the stop command and retain the view refresh choice.

            Returns:
                JsonMap: Stop acknowledgment and refresh policy.
            """
            response = self.client.request("stop")
            return {"response": response, "refresh_after_stop": refresh_after_stop}

        self._submit(action, self._stop_complete)

    def _stop_complete(self, result: object) -> None:
        """Refresh status after receiving the stop acknowledgement.

        Args:
            result (object): Stop response from IPC.

        Returns:
            None: Notifies the user and refreshes the displayed state.
        """
        should_refresh = (
            isinstance(result, dict) and result.get("refresh_after_stop") is True
        )
        self.operation_finished.emit("Recorder is stopping")
        self.stopped.emit()
        if should_refresh:
            self.refresh()

    def mark_incident(self, description: str = "User marked incident") -> None:
        """Record an incident marker while preserving worker responsiveness.

        Args:
            description (str): Short user supplied incident description.

        Returns:
            None: Queues the marker command and refreshes incidents.
        """
        self._submit(
            lambda: self.client.request("mark", description=description),
            lambda result: self.operation_finished.emit("Incident marked"),
        )
        self.refresh()

    def describe_incident(self, incident_id: str, description: str,
                          sentry_id: str | None = None) -> None:
        """Update user notes for an incident.

        Args:
            incident_id (str): Stable incident identifier.
            description (str): User supplied incident description.
            sentry_id (str | None): Optional external reference identifier.

        Returns:
            None: Queues the incident update.
        """
        self._selected_incident_id = incident_id
        self._submit(
            lambda: self.client.request(
                "describe", incident_id=incident_id,
                description=description, sentry_id=sentry_id,
            ),
            lambda result: self.operation_finished.emit("Incident details saved"),
        )
        self.refresh()

    def save_settings(self, settings: RecorderSettings) -> None:
        """Persist user preferences off the GUI thread.

        Args:
            settings (RecorderSettings): Validated settings value to save.

        Returns:
            None: Schedules settings persistence.
        """
        self._submit(
            lambda: save_settings(self.data_directory, settings),
            lambda result: self._settings_saved(settings),
        )

    def _settings_saved(self, settings: RecorderSettings) -> None:
        """Update the active settings view after persistence completes.

        Args:
            settings (RecorderSettings): Successfully saved settings.

        Returns:
            None: Publishes current settings and a completion notice.
        """
        self._settings = settings
        self.settings_changed.emit(settings)
        self.operation_finished.emit("Settings saved; restart recorder to apply sources")

    def export_preview(self, incident_id: str) -> None:
        """Build an export category preview without writing an archive.

        Args:
            incident_id (str): Incident to preview for export.

        Returns:
            None: Runs the privacy preview asynchronously.
        """
        self._submit(
            lambda: support_archive_preview(self.data_directory, incident_id),
            self._export_preview_ready,
        )

    def _export_preview_ready(self, result: object) -> None:
        """Publish the reviewed archive categories for confirmation.

        Args:
            result (object): Preview response from the archive service.

        Returns:
            None: Forwards the preview through the shared completion signal.
        """
        self.export_preview_ready.emit(result)

    def export_incident(self, incident_id: str, destination: Path,
                        include_raw_fdr: bool) -> None:
        """Export an incident snapshot with explicit raw FDR consent.

        Args:
            incident_id (str): Incident to export.
            destination (Path): Destination ZIP archive.
            include_raw_fdr (bool): Explicit user choice for original FDR files.

        Returns:
            None: Creates the archive asynchronously.
        """
        self._submit(
            lambda: export_recorded_incident(
                self.data_directory, incident_id, destination,
                include_raw_fdr=include_raw_fdr,
            ),
            lambda result: self.operation_finished.emit(f"Export saved: {result}"),
        )

    def import_archive(self, archive_path: Path) -> None:
        """Validate and open an archive for offline analysis.

        Args:
            archive_path (Path): User selected support archive.

        Returns:
            None: Validates the archive asynchronously without extraction.
        """
        def action() -> JsonMap:
            """Validate the archive and read a bounded initial timeline page.

            Returns:
                JsonMap: Offline manifest and timeline rows.
            """
            archive = open_support_archive(archive_path)
            return {
                "manifest": archive.manifest,
                "events": archive.read_events(500),
            }

        self._submit(action, self._archive_imported)

    def _archive_imported(self, result: object) -> None:
        """Publish the validated offline archive content.

        Args:
            result (object): Bounded import result from the archive worker.

        Returns:
            None: Forwards the result to the offline archive view.
        """
        self.archive_import_ready.emit(result)
        self.operation_finished.emit("Offline archive opened")

    def analyze_csv_file(self, csv_path: Path) -> None:
        """Analyze a converted CSV file outside the GUI thread.

        Args:
            csv_path (Path): Converted FDR CSV selected by the user.

        Returns:
            None: Schedules offline analysis.
        """
        self._submit(lambda: analyze_csv(csv_path), self.analysis_changed.emit)

    def convert_and_analyze(self, fdr_path: Path, csv_path: Path) -> None:
        """Convert a selected FDR file, then analyze its CSV output.

        Args:
            fdr_path (Path): Original FDR file selected by the user.
            csv_path (Path): Destination for converted CSV data.

        Returns:
            None: Converts and analyzes in one worker-pool action.
        """
        def action() -> object:
            """Convert the selected FDR file and analyze its output.

            Returns:
                object: Analysis mapping from the FDR service.
            """
            converter_directory = (
                self._settings.converter_directory if self._settings else None
            )
            with TemporaryDirectory(prefix="fbw-recorder-fdr-") as temp_directory:
                temporary_csv = Path(temp_directory) / csv_path.name
                convert_fdr(fdr_path, temporary_csv, converter_directory)
                return analyze_csv(temporary_csv)

        self._submit(action, self.analysis_changed.emit)
