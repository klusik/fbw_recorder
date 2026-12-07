# Project: FBW Recorder
# Repository: https://github.com/klusik/fbw_recorder
# File: tests/gui/test_desktop.py
# Module Type: GUI Test
# Purpose: Smoke test native desktop pages and bounded Qt models.
# Responsibilities: Verify the Qt Widgets shell and stable row identity.
# Author: Rudolf Klusal
# License: GPL-3.0-only
"""Smoke tests for the PySide6 desktop shell."""

from pathlib import Path

from PySide6.QtCore import QObject, Qt, Signal
from pytestqt.qtbot import QtBot

from fbw_recorder.infrastructure.settings import RecorderSettings
from fbw_recorder.presentation.event_models import EventTableModel
from fbw_recorder.views.main_window import MainWindow, NAVIGATION_PAGES


class DummyController(QObject):
    """Provide inert application signals for view-only smoke coverage."""

    status_changed = Signal(object)
    events_changed = Signal(object)
    incidents_changed = Signal(object)
    settings_changed = Signal(object)
    analysis_changed = Signal(object)
    export_preview_ready = Signal(object)
    archive_import_ready = Signal(object)
    operation_finished = Signal(str)
    operation_failed = Signal(str)

    def refresh(self) -> None:
        """Accept a refresh action without external I/O.

        Returns:
            None: No operation is required by this test controller.
        """

    def start_recording(self) -> None:
        """Accept a start action without external I/O.

        Returns:
            None: No operation is required by this test controller.
        """

    def stop_recording(self) -> None:
        """Accept a stop action without external I/O.

        Returns:
            None: No operation is required by this test controller.
        """

    def mark_incident(self) -> None:
        """Accept an incident action without external I/O.

        Returns:
            None: No operation is required by this test controller.
        """

    def save_settings(self, settings: RecorderSettings) -> None:
        """Capture settings passed by the preferences view.

        Args:
            settings (RecorderSettings): Settings value submitted by the view.

        Returns:
            None: Stores the submitted value for assertions.
        """
        self.saved_settings = settings


def test_main_window_exposes_native_navigation(qtbot: QtBot) -> None:
    """Create the main widget and check all primary workspaces.

    Args:
        qtbot (QtBot): pytest-qt fixture that manages widget lifetime.

    Returns:
        None: Asserts the visible navigation contract.
    """
    window = MainWindow(DummyController())
    qtbot.addWidget(window)
    assert window.navigation.count() == len(NAVIGATION_PAGES)
    assert [window.navigation.tabText(index) for index in range(
        window.navigation.count()
    )] == list(NAVIGATION_PAGES)
    assert window.pages.count() == len(NAVIGATION_PAGES)


def test_event_model_is_bounded_and_keeps_stable_identity() -> None:
    """Ensure large event pages remain bounded and retain row identifiers.

    Returns:
        None: Asserts the table model's memory bound and identity role.
    """
    model = EventTableModel()
    model.replace_rows([
        {"id": row_id, "utc": "2026-01-01T00:00:00Z"}
        for row_id in range(5_100)
    ])
    assert model.rowCount() == 5_000
    assert model.data(model.index(0, 0), Qt.ItemDataRole.UserRole) == 100


def test_settings_save_preserves_simconnect_library(qtbot: QtBot,
                                                      tmp_path: Path) -> None:
    """Preserve the explicitly selected SDK DLL path when saving settings.

    Args:
        qtbot (QtBot): pytest-qt fixture managing the window lifetime.
        tmp_path (Path): Temporary location used for the DLL path fixture.

    Returns:
        None: Asserts the saved settings retain the local DLL path.
    """
    library_path = tmp_path / "SimConnect.dll"
    controller = DummyController()
    window = MainWindow(controller)
    qtbot.addWidget(window)
    window._show_settings(RecorderSettings(simconnect_library=library_path))
    window._save_settings()
    assert controller.saved_settings.simconnect_library == library_path
