# Project: FBW Recorder
# Repository: https://github.com/klusik/fbw_recorder
# File: src/fbw_recorder/views/main_window.py
# Module Type: View
# Purpose: Present the native FBW Recorder desktop experience.
# Responsibilities: Navigation, status display and user intent signals.
# Author: Rudolf Klusal
# License: GPL-3.0-only
"""Main Qt Widgets window and its Overview, timeline and analysis pages."""

import json
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QStackedWidget,
    QTableView,
    QTabWidget,
    QToolBar,
    QVBoxLayout,
    QWidget,
    QSystemTrayIcon,
)

from fbw_recorder.controllers.desktop_controller import DesktopController
from fbw_recorder.presentation.charts import MetricChart
from fbw_recorder.presentation.event_models import (
    EventTableModel,
    IncidentTableModel,
)

NAVIGATION_PAGES = (
    "Overview", "Timeline", "Performance", "Flight Data",
    "FDR Analysis", "Incidents", "Settings",
)


class MainWindow(QMainWindow):
    """Build the main native window and bind it to a controller.

    Args:
        controller (DesktopController): Asynchronous application controller.
        parent (QWidget | None): Optional Qt owner.
    """

    mark_requested = Signal()
    exit_requested = Signal()

    def __init__(self, controller: DesktopController,
                 parent: QWidget | None = None) -> None:
        """Create pages, actions and controller connections.

        Args:
            controller (DesktopController): Application controller.
            parent (QWidget | None): Optional Qt owner.

        Returns:
            None: Initializes the main window and visible Overview page.
        """
        super().__init__(parent)
        self.controller = controller
        self.tray_available = False
        self._selected_incident_id: str | None = None
        self._pending_export_id: str | None = None
        self._settings_value: object | None = None
        self._incident_rows: list[dict[str, object]] = []
        self._event_signature: tuple[object, ...] | None = None
        self._incident_signature: tuple[object, ...] | None = None
        self.setWindowTitle("FBW Recorder")
        self.resize(1120, 760)
        self._build_shell()
        self._connect_controller()
        self._connect_actions()

    def _build_shell(self) -> None:
        """Create navigation, toolbar and page stack.

        Returns:
            None: Adds the complete top-level widget layout.
        """
        central = QWidget(self)
        layout = QHBoxLayout(central)
        self.navigation = QTabWidget()
        self.navigation.setTabPosition(QTabWidget.TabPosition.West)
        self.navigation.setDocumentMode(True)
        self.pages = QStackedWidget()
        self.overview = self._overview_page()
        self.timeline = self._timeline_page()
        self.performance = self._performance_page()
        self.flight_data = self._flight_data_page()
        self.fdr_analysis = self._fdr_page()
        self.incidents = self._incidents_page()
        self.settings = self._settings_page()
        for title, page in zip(NAVIGATION_PAGES, (
            self.overview, self.timeline, self.performance, self.flight_data,
            self.fdr_analysis, self.incidents, self.settings,
        )):
            self.pages.addWidget(page)
            self.navigation.addTab(QWidget(), title)
        self.navigation.currentChanged.connect(self.pages.setCurrentIndex)
        layout.addWidget(self.navigation)
        layout.addWidget(self.pages, 1)
        self.setCentralWidget(central)
        toolbar = QToolBar("Recorder", self)
        toolbar.setMovable(False)
        self.addToolBar(toolbar)
        self.start_action = QAction("Start / reconnect", self)
        self.stop_action = QAction("Stop recorder", self)
        self.mark_action = QAction("Mark incident", self)
        self.mark_action.setShortcut(QKeySequence("Ctrl+Shift+F9"))
        toolbar.addAction(self.start_action)
        toolbar.addAction(self.stop_action)
        toolbar.addSeparator()
        toolbar.addAction(self.mark_action)
        self.statusBar().showMessage("Recorder is not running")

    def closeEvent(self, event: object) -> None:
        """Hide to tray when available, otherwise close normally.

        Args:
            event (object): Qt close event supplied by the framework.

        Returns:
            None: Accepts the close or keeps the tray-owned window alive.
        """
        if self.tray_available:
            event.ignore()
            self.hide()
            self.statusBar().showMessage("FBW Recorder is still running in the tray")
            return
        event.ignore()
        self.exit_requested.emit()

    def _overview_page(self) -> QWidget:
        """Create the compact recorder status and primary action view.

        Returns:
            QWidget: Overview page widget.
        """
        page = QWidget()
        layout = QVBoxLayout(page)
        heading = QLabel("Flight recorder")
        heading.setStyleSheet("font-size: 22px; font-weight: 600")
        layout.addWidget(heading)
        self.recording_label = QLabel("Recorder is not running")
        self.recording_label.setStyleSheet("font-size: 18px; font-weight: 600")
        layout.addWidget(self.recording_label)
        self.flight_summary = QLabel("No active flight")
        layout.addWidget(self.flight_summary)
        actions = QHBoxLayout()
        self.mark_button = QPushButton("Mark incident")
        self.mark_button.setMinimumHeight(38)
        self.export_button = QPushButton("Export support ZIP…")
        self.export_button.setMinimumHeight(38)
        actions.addWidget(self.mark_button)
        actions.addWidget(self.export_button)
        actions.addStretch(1)
        layout.addLayout(actions)
        self.resource_summary = QLabel("Waiting for recorder status")
        self.resource_summary.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        layout.addWidget(self.resource_summary)
        self.source_summary = QLabel("Data sources have not been checked")
        layout.addWidget(self.source_summary)
        layout.addStretch(1)
        return page

    def _timeline_page(self) -> QWidget:
        """Create a bounded event timeline table.

        Returns:
            QWidget: Timeline page widget.
        """
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addWidget(QLabel("Timeline"))
        filters = QHBoxLayout()
        self.source_filter = QComboBox()
        self.source_filter.addItems(("All sources", "simconnect", "aircraft",
                                     "fdr", "coherent", "simbridge", "windows"))
        self.severity_filter = QComboBox()
        self.severity_filter.addItems(("All severities", "info", "warning", "error"))
        filters.addWidget(QLabel("Source"))
        filters.addWidget(self.source_filter)
        filters.addWidget(QLabel("Severity"))
        filters.addWidget(self.severity_filter)
        filters.addStretch(1)
        layout.addLayout(filters)
        self.event_model = EventTableModel()
        self.event_table = QTableView()
        self.event_table.setModel(self.event_model)
        self.event_table.setAlternatingRowColors(True)
        self.event_table.setSortingEnabled(False)
        self.event_table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.event_table)
        self.source_filter.currentTextChanged.connect(self._filter_events)
        self.severity_filter.currentTextChanged.connect(self._filter_events)
        self._all_events: list[dict[str, object]] = []
        return page

    def _performance_page(self) -> QWidget:
        """Create native charts for available process metrics.

        Returns:
            QWidget: Performance page widget.
        """
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addWidget(QLabel("Performance"))
        self.performance_note = QLabel("Charts appear when metric history is available.")
        layout.addWidget(self.performance_note)
        self.performance_charts: dict[str, MetricChart] = {}
        for name in ("CPU", "Memory", "GPU", "VRAM"):
            chart = MetricChart(name)
            self.performance_charts[name] = chart
            layout.addWidget(chart)
        layout.addStretch(1)
        return page

    def _flight_data_page(self) -> QWidget:
        """Create a filtered view of flight and system telemetry events.

        Returns:
            QWidget: Flight Data page widget.
        """
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addWidget(QLabel("Flight Data"))
        self.flight_data_note = QLabel(
            "Flight variables and system observations appear as they are recorded."
        )
        layout.addWidget(self.flight_data_note)
        self.flight_data_model = EventTableModel()
        self.flight_data_table = QTableView()
        self.flight_data_table.setModel(self.flight_data_model)
        self.flight_data_table.setAlternatingRowColors(True)
        self.flight_data_table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.flight_data_table)
        return page

    def _fdr_page(self) -> QWidget:
        """Create offline FDR file selection and chart workspace.

        Returns:
            QWidget: FDR Analysis page widget.
        """
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addWidget(QLabel("FDR Analysis"))
        layout.addWidget(QLabel(
            "Analyze a local CSV or convert an FDR file with a configured tool."
        ))
        actions = QHBoxLayout()
        self.open_fdr_button = QPushButton("Open FDR or CSV…")
        self.open_archive_button = QPushButton("Open support archive…")
        actions.addWidget(self.open_fdr_button)
        actions.addWidget(self.open_archive_button)
        actions.addStretch(1)
        layout.addLayout(actions)
        self.analysis_summary = QLabel("No offline analysis loaded")
        layout.addWidget(self.analysis_summary)
        self.analysis_interaction_note = QLabel(
            "Scroll to zoom; drag horizontally to pan. Charts in a group share time."
        )
        layout.addWidget(self.analysis_interaction_note)
        self.analysis_tabs = QTabWidget()
        layout.addWidget(self.analysis_tabs, 1)
        return page

    def _incidents_page(self) -> QWidget:
        """Create incident selection, editing and export controls.

        Returns:
            QWidget: Incidents page widget.
        """
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addWidget(QLabel("Incidents"))
        self.incident_model = IncidentTableModel()
        self.incident_table = QTableView()
        self.incident_table.setModel(self.incident_model)
        self.incident_table.setSelectionBehavior(
            QTableView.SelectionBehavior.SelectRows
        )
        self.incident_table.setSelectionMode(
            QTableView.SelectionMode.SingleSelection
        )
        self.incident_table.setAlternatingRowColors(True)
        self.incident_table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.incident_table, 1)
        editor = QFormLayout()
        self.incident_description = QLineEdit()
        self.incident_sentry = QLineEdit()
        self.incident_sentry.setPlaceholderText("Optional reference")
        editor.addRow("Description", self.incident_description)
        editor.addRow("Reference", self.incident_sentry)
        layout.addLayout(editor)
        buttons = QHBoxLayout()
        self.save_incident_button = QPushButton("Save details")
        self.export_incident_button = QPushButton("Export selected…")
        buttons.addWidget(self.save_incident_button)
        buttons.addWidget(self.export_incident_button)
        buttons.addStretch(1)
        layout.addLayout(buttons)
        self.incident_table.selectionModel().currentRowChanged.connect(
            self._incident_selected
        )
        return page

    def _settings_page(self) -> QWidget:
        """Create concise recorder settings and privacy disclosure.

        Returns:
            QWidget: Settings page widget.
        """
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addWidget(QLabel("Settings"))
        self.settings_summary = QLabel("Loading local recorder preferences…")
        self.settings_summary.setWordWrap(True)
        layout.addWidget(self.settings_summary)
        form = QFormLayout()
        self.source_checks: dict[str, QCheckBox] = {}
        for source in (
            "simconnect", "aircraft", "fdr", "coherent", "simbridge",
            "performance", "windows",
        ):
            check = QCheckBox(source)
            self.source_checks[source] = check
            form.addRow("Data source", check)
        self.disk_budget = QSpinBox()
        self.disk_budget.setRange(256, 65_536)
        self.disk_budget.setSuffix(" MiB")
        self.pre_seconds = QSpinBox()
        self.pre_seconds.setRange(0, 7 * 24 * 60 * 60)
        self.pre_seconds.setSuffix(" seconds")
        self.post_seconds = QSpinBox()
        self.post_seconds.setRange(0, 24 * 60 * 60)
        self.post_seconds.setSuffix(" seconds")
        self.hotkey_edit = QLineEdit()
        self.simconnect_library_edit = QLineEdit()
        self.simconnect_library_edit.setPlaceholderText("Automatic runtime discovery")
        self.simconnect_library_button = QPushButton("Browse…")
        simconnect_row = QWidget()
        simconnect_layout = QHBoxLayout(simconnect_row)
        simconnect_layout.setContentsMargins(0, 0, 0, 0)
        simconnect_layout.addWidget(self.simconnect_library_edit, 1)
        simconnect_layout.addWidget(self.simconnect_library_button)
        form.addRow("Disk budget", self.disk_budget)
        form.addRow("Pre-incident window", self.pre_seconds)
        form.addRow("Post-incident window", self.post_seconds)
        form.addRow("Incident shortcut", self.hotkey_edit)
        form.addRow("SimConnect DLL override", simconnect_row)
        layout.addLayout(form)
        self.save_settings_button = QPushButton("Save settings")
        layout.addWidget(self.save_settings_button)
        self.privacy_note = QLabel(
            "Diagnostics stay on this computer. Nothing is sent automatically. "
            "Before export, review included categories. Raw FDR files and original "
            "logs may contain personal information and require explicit choice."
        )
        self.privacy_note.setWordWrap(True)
        layout.addWidget(self.privacy_note)
        self.settings_refresh_button = QPushButton("Reload recorder status")
        layout.addWidget(self.settings_refresh_button)
        layout.addStretch(1)
        return page

    def _connect_controller(self) -> None:
        """Connect application signals to view update handlers.

        Returns:
            None: Connects model and status updates.
        """
        self.controller.status_changed.connect(self._show_status)
        self.controller.events_changed.connect(self._show_events)
        self.controller.incidents_changed.connect(self._show_incidents)
        self.controller.settings_changed.connect(self._show_settings)
        self.controller.analysis_changed.connect(self._show_analysis)
        self.controller.export_preview_ready.connect(self._confirm_export)
        self.controller.archive_import_ready.connect(self._show_archive)
        self.controller.operation_finished.connect(self._show_message)
        self.controller.operation_failed.connect(self._show_failure)

    def _connect_actions(self) -> None:
        """Connect visible controls to controller operations.

        Returns:
            None: Binds user intent to asynchronous handlers.
        """
        self.start_action.triggered.connect(self.controller.start_recording)
        self.stop_action.triggered.connect(self.controller.stop_recording)
        self.mark_action.triggered.connect(self.controller.mark_incident)
        self.mark_button.clicked.connect(self.controller.mark_incident)
        self.export_button.clicked.connect(self._choose_incident_export)
        self.settings_refresh_button.clicked.connect(self.controller.refresh)
        self.save_settings_button.clicked.connect(self._save_settings)
        self.simconnect_library_button.clicked.connect(self._choose_simconnect_library)
        self.save_incident_button.clicked.connect(self._save_incident)
        self.export_incident_button.clicked.connect(self._choose_incident_export)
        self.open_fdr_button.clicked.connect(self._open_fdr)
        self.open_archive_button.clicked.connect(self._open_archive)

    def _show_status(self, value: object) -> None:
        """Display status fields and truthful per-source availability.

        Args:
            value (object): Status mapping from recorder IPC.

        Returns:
            None: Updates summary labels and action availability.
        """
        if not isinstance(value, dict):
            return
        recording = bool(value.get("recording", False))
        sources = value.get("sources", [])
        source_rows = sources if isinstance(sources, list) else []
        healthy = any(
            isinstance(source, dict)
            and source.get("state") == "recording"
            and int(source.get("events", 0)) > 0
            for source in source_rows
        )
        state = "Recording data" if recording and healthy else (
            "Recorder active; waiting for data" if recording else "Not recording"
        )
        self.recording_label.setText(state)
        self.statusBar().showMessage(state)
        aircraft = value.get("aircraft") or "Aircraft not detected"
        simulator = value.get("simulator") or "Simulator not detected"
        session = value.get("session_id") or "No active flight"
        self.flight_summary.setText(f"{aircraft} · {simulator} · {session}")
        self.resource_summary.setText(
            f"Events: {value.get('event_count', 0)}    "
            f"Local storage: {value.get('storage_bytes', 0)} bytes"
        )
        self.source_summary.setText(self._source_text(sources))

    def _source_text(self, sources: object) -> str:
        """Format source state summaries for the overview.

        Args:
            sources (object): Source list returned by IPC.

        Returns:
            str: Compact source availability text.
        """
        if not isinstance(sources, list) or not sources:
            return "No data sources are available"
        parts = []
        for source in sources:
            if isinstance(source, dict):
                parts.append(f"{source.get('source', 'source')}: "
                             f"{source.get('state', 'unknown')}")
        return "Sources    " + "    ".join(parts)

    def _show_events(self, value: object) -> None:
        """Refresh timeline and flight data while preserving event page bounds.

        Args:
            value (object): Paginated events response from IPC.

        Returns:
            None: Updates presentation models.
        """
        if not isinstance(value, dict):
            return
        rows = value.get("events", [])
        next_events = [row for row in rows if isinstance(row, dict)] \
            if isinstance(rows, list) else []
        signature = tuple(row.get("id") for row in next_events)
        if signature == self._event_signature:
            return
        self._event_signature = signature
        self._all_events = next_events
        self._filter_events()
        flight_rows = [
            row for row in self._all_events
            if row.get("source") in ("simconnect", "performance", "windows")
        ]
        self.flight_data_model.replace_rows(flight_rows)
        self._update_performance_charts()

    def _update_performance_charts(self) -> None:
        """Refresh historical process charts from the current bounded events.

        Returns:
            None: Updates CPU and memory series when samples are present.
        """
        performance_rows = [
            row for row in self._all_events if row.get("source") == "performance"
        ]
        cpu_values: list[float] = []
        memory_values: list[float] = []
        for row in performance_rows:
            payload = row.get("payload")
            if not isinstance(payload, dict):
                continue
            cpu = payload.get("cpu_percent")
            memory = payload.get("working_set_bytes")
            if isinstance(cpu, (int, float)):
                cpu_values.append(float(cpu))
            if isinstance(memory, (int, float)):
                memory_values.append(float(memory) / (1024 * 1024))
        self.performance_charts["CPU"].set_series(cpu_values)
        self.performance_charts["Memory"].set_series(memory_values)

    def _filter_events(self) -> None:
        """Apply selected source and severity filters to the current page.

        Returns:
            None: Updates only currently bounded event rows.
        """
        source = self.source_filter.currentText()
        severity = self.severity_filter.currentText()
        rows = [
            row for row in self._all_events
            if (source == "All sources" or row.get("source") == source)
            and (severity == "All severities" or row.get("severity") == severity)
        ]
        scroll_position = self.event_table.verticalScrollBar().value()
        self.event_model.replace_rows(rows)
        self.event_table.verticalScrollBar().setValue(scroll_position)

    def _show_incidents(self, value: object) -> None:
        """Refresh incidents and restore selection by stable identifier.

        Args:
            value (object): Incident response from IPC.

        Returns:
            None: Updates the incident table and selected row.
        """
        if not isinstance(value, dict):
            return
        rows = value.get("incidents", [])
        next_rows = [row for row in rows if isinstance(row, dict)] \
            if isinstance(rows, list) else []
        signature = tuple(
            (row.get("id"), row.get("description"), row.get("kind"),
             row.get("sentry_id")) for row in next_rows
        )
        if signature == self._incident_signature:
            return
        self._incident_signature = signature
        self._incident_rows = next_rows
        self.incident_model.replace_rows(self._incident_rows)
        if self._selected_incident_id:
            for row_index, row in enumerate(self._incident_rows):
                if row.get("id") == self._selected_incident_id:
                    self.incident_table.selectRow(row_index)
                    break

    def _incident_selected(self, current: object, previous: object) -> None:
        """Load selected incident details into the inline editor.

        Args:
            current (object): New current table index.
            previous (object): Previous table index, unused.

        Returns:
            None: Updates the editor for the selected incident.
        """
        del previous
        if not current.isValid():
            return
        incident_id = self.incident_model.data(
            self.incident_model.index(current.row(), 0), Qt.ItemDataRole.UserRole
        )
        self._selected_incident_id = str(incident_id) if incident_id else None
        if self._selected_incident_id:
            row = next((item for item in self._incident_rows
                        if item.get("id") == self._selected_incident_id), {})
            self.incident_description.setText(str(row.get("description", "")))
            self.incident_sentry.setText(str(row.get("sentry_id", "")))

    def _save_incident(self) -> None:
        """Save the selected incident's description and reference.

        Returns:
            None: Dispatches an update when an incident is selected.
        """
        if self._selected_incident_id:
            self.controller.describe_incident(
                self._selected_incident_id,
                self.incident_description.text().strip(),
                self.incident_sentry.text().strip() or None,
            )

    def _choose_incident_export(self) -> None:
        """Preview categories and request an incident archive destination.

        Returns:
            None: Runs a privacy preview before opening the save dialog.
        """
        incident_id = self._selected_incident_id
        if not incident_id:
            QMessageBox.information(self, "Export support ZIP", "Select an incident first.")
            return
        self._pending_export_id = incident_id
        self.controller.export_preview(incident_id)

    def _confirm_export(self, preview: object) -> None:
        """Show privacy categories, then begin export after explicit confirmation.

        Args:
            preview (object): Service-provided categories and sensitive data notice.

        Returns:
            None: Opens the save dialog only after the user reviews categories.
        """
        text = json.dumps(preview, indent=2, default=str)
        dialog = QDialog(self)
        dialog.setWindowTitle("Review export contents")
        layout = QVBoxLayout(dialog)
        explanation = QLabel(
            "Review the categories below. Raw FDR and original logs may contain "
            "personal information and are not guaranteed anonymous."
        )
        explanation.setWordWrap(True)
        layout.addWidget(explanation)
        categories = QLabel(text)
        categories.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        categories.setWordWrap(True)
        layout.addWidget(categories)
        include_raw = QCheckBox("Include original raw FDR files")
        layout.addWidget(include_raw)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Cancel
            | QDialogButtonBox.StandardButton.Save
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        destination, _ = QFileDialog.getSaveFileName(
            self, "Save support archive", "FBW_Diagnostics.zip", "ZIP archives (*.zip)"
        )
        if destination:
            self.controller.export_incident(
                self._pending_export_id, Path(destination), include_raw.isChecked()
            )

    def _open_fdr(self) -> None:
        """Open a local FDR or CSV file for offline analysis.

        Returns:
            None: Dispatches conversion or analysis on a worker thread.
        """
        filename, _ = QFileDialog.getOpenFileName(
            self, "Open flight data", "", "Flight data (*.fdr *.csv);;All files (*)"
        )
        if not filename:
            return
        source = Path(filename)
        if source.suffix.lower() == ".csv":
            self.controller.analyze_csv_file(source)
            return
        destination = source.with_suffix(".converted.csv")
        self.controller.convert_and_analyze(source, destination)

    def _open_archive(self) -> None:
        """Validate a support archive for offline use.

        Returns:
            None: Opens a native file picker and dispatches archive validation.
        """
        filename, _ = QFileDialog.getOpenFileName(
            self, "Open support archive", "", "ZIP archives (*.zip)"
        )
        if filename:
            self.controller.import_archive(Path(filename))

    def _show_analysis(self, value: object) -> None:
        """Display bounded FDR analyses with synchronized chart tabs.

        Args:
            value (object): Analysis result mapping.

        Returns:
            None: Rebuilds the offline analysis tabs.
        """
        if not isinstance(value, dict):
            return
        self.analysis_tabs.clear()
        self._fdr_charts: list[MetricChart] = []
        analyses = value.get("analyses", [])
        self.analysis_summary.setText(
            f"{value.get('row_count', 0)} samples · "
            f"{len(analyses) if isinstance(analyses, list) else 0} analyses"
        )
        if isinstance(analyses, list):
            for analysis in analyses:
                if not isinstance(analysis, dict) or not analysis.get("available"):
                    continue
                tab = QWidget()
                layout = QVBoxLayout(tab)
                series_list = analysis.get("series", [])
                if isinstance(series_list, list):
                    for series in series_list:
                        if not isinstance(series, dict):
                            continue
                        chart = MetricChart(
                            f"{series.get('name', 'Series')} ({series.get('unit', '')})"
                        )
                        chart.set_series(series.get("y", []), series.get("x", []))
                        layout.addWidget(chart)
                        self._fdr_charts.append(chart)
                layout.addStretch(1)
                self.analysis_tabs.addTab(tab, str(analysis.get("name", "Analysis")))
        for chart in self._fdr_charts:
            for sibling in self._fdr_charts:
                if sibling is not chart:
                    chart.viewport_changed.connect(sibling.set_viewport)

    def _show_archive(self, value: object) -> None:
        """Display imported archive metadata and its initial offline event page.

        Args:
            value (object): Validated manifest and bounded timeline rows.

        Returns:
            None: Adds the imported evidence as an offline analysis tab.
        """
        if not isinstance(value, dict):
            return
        manifest = value.get("manifest")
        events = value.get("events", [])
        page = QWidget()
        layout = QVBoxLayout(page)
        label = QLabel(
            f"Validated archive · {len(events) if isinstance(events, list) else 0} "
            "timeline rows loaded"
        )
        layout.addWidget(label)
        table_model = EventTableModel()
        table = QTableView()
        table.setModel(table_model)
        table.setAlternatingRowColors(True)
        table.horizontalHeader().setStretchLastSection(True)
        table_model.replace_rows(
            [row for row in events if isinstance(row, dict)]
            if isinstance(events, list) else []
        )
        layout.addWidget(table)
        if isinstance(manifest, dict):
            details = QLabel(f"Schema {manifest.get('schema', 'unknown')} · "
                             f"Incident {manifest.get('incident_id', 'unknown')}")
            layout.addWidget(details)
        self.analysis_tabs.addTab(page, "Offline archive")
        self.navigation.setCurrentIndex(NAVIGATION_PAGES.index("FDR Analysis"))

    def _show_settings(self, settings: object) -> None:
        """Display local preference values without leaking filesystem details.

        Args:
            settings (object): Recorder settings dataclass.

        Returns:
            None: Updates a concise settings summary.
        """
        directories = getattr(settings, "work_directories", ())
        self._settings_value = settings
        enabled = getattr(settings, "enabled_sources", ())
        for source, checkbox in self.source_checks.items():
            checkbox.setChecked(source in enabled)
        self.disk_budget.setValue(
            max(256, int(getattr(settings, "disk_budget_bytes", 0)) // (1024 * 1024))
        )
        self.pre_seconds.setValue(int(getattr(settings, "pre_seconds", 0)))
        self.post_seconds.setValue(int(getattr(settings, "post_seconds", 0)))
        self.hotkey_edit.setText(str(getattr(settings, "hotkey", "")))
        library_path = getattr(settings, "simconnect_library", None)
        self.simconnect_library_edit.setText(str(library_path or ""))
        self.mark_action.setShortcut(QKeySequence(self.hotkey_edit.text()))
        self.settings_summary.setText(
            f"Enabled sources: {', '.join(getattr(settings, 'enabled_sources', ()))}\n"
            f"Working directories: {len(directories)} configured\n"
            f"Retention window: {getattr(settings, 'pre_seconds', 0)} s before, "
            f"{getattr(settings, 'post_seconds', 0)} s after incident\n"
            f"Hotkey: {getattr(settings, 'hotkey', 'not configured')}"
        )

    def _save_settings(self) -> None:
        """Save editable preference fields while retaining directory choices.

        Returns:
            None: Requests validated settings persistence from the controller.
        """
        current = self._settings_value
        if current is None:
            self.statusBar().showMessage("Settings are still loading")
            return
        updated = replace(
            current,
            enabled_sources=tuple(
                source for source, checkbox in self.source_checks.items()
                if checkbox.isChecked()
            ),
            disk_budget_bytes=self.disk_budget.value() * 1024 * 1024,
            pre_seconds=self.pre_seconds.value(),
            post_seconds=self.post_seconds.value(),
            hotkey=self.hotkey_edit.text().strip() or current.hotkey,
            simconnect_library=(
                Path(self.simconnect_library_edit.text().strip())
                if self.simconnect_library_edit.text().strip() else None
            ),
        )
        self.controller.save_settings(updated)

    def _choose_simconnect_library(self) -> None:
        """Select an optional local SimConnect SDK DLL.

        Returns:
            None: Places the user-selected absolute path into Settings.
        """
        current_path = self.simconnect_library_edit.text().strip()
        filename, _ = QFileDialog.getOpenFileName(
            self, "Select SimConnect SDK library", current_path,
            "Windows libraries (*.dll);;All files (*)",
        )
        if filename:
            self.simconnect_library_edit.setText(filename)

    def _show_message(self, message: object) -> None:
        """Display a short operation result in the status bar.

        Args:
            message (object): Result text from controller.

        Returns:
            None: Updates the status bar message.
        """
        self.statusBar().showMessage(str(message), 8_000)

    def _show_failure(self, detail: str) -> None:
        """Display a non-modal technical failure summary.

        Args:
            detail (str): Failure description from the worker boundary.

        Returns:
            None: Keeps technical detail available in the status bar.
        """
        self.statusBar().showMessage(f"Operation failed: {detail}", 12_000)
