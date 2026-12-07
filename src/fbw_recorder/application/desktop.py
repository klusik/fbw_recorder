# Project: FBW Recorder
# Repository: https://github.com/klusik/fbw_recorder
# File: src/fbw_recorder/application/desktop.py
# Module Type: Application
# Purpose: Compose and run the native desktop application.
# Responsibilities: Qt lifecycle, tray, hotkey and optional desktop smoke flow.
# Author: Rudolf Klusal
# License: GPL-3.0-only
"""Qt application composition root for FBW Recorder desktop mode."""

import json
import sys
from pathlib import Path
from time import monotonic

from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QApplication, QMenu, QStyle, QSystemTrayIcon

from fbw_recorder.application.hotkey import (
    NativeHotkeyFilter,
    register_incident_hotkey,
    unregister_incident_hotkey,
)
from fbw_recorder.controllers.desktop_controller import DesktopController
from fbw_recorder.services.client import RecorderClient
from fbw_recorder.views.main_window import MainWindow

# Type: int; Units: milliseconds; Scope: explicit desktop smoke mode.
# Consumers: run_desktop timeout timer. Rationale: Bound native verification.
SMOKE_TIMEOUT_MS = 25_000

# Type: int. Units: milliseconds. Scope: explicit desktop smoke mode.
# Consumers: Qt heartbeat measurement. Rationale: sample event delivery
# while the actual window starts its recorder without adding live GUI work.
SMOKE_HEARTBEAT_MS = 20


def _checkpoint(result: Path | None, stage: str) -> None:
    """Retain the latest startup checkpoint for explicit smoke runs.

    Args:
        result (Path | None): The caller's disposable evidence file when set.
        stage (str): Current native startup operation.

    Returns:
        None: The verification launcher can diagnose a blocked startup.
    """
    if result is not None:
        result.parent.mkdir(parents=True, exist_ok=True)
        result.write_text(
            json.dumps({"status": "BLOCKED", "stage": stage}), encoding="utf-8"
        )


def run_desktop(data_directory: Path, smoke_result: Path | None = None) -> int:
    """Run the native Qt desktop application.

    Args:
        data_directory (Path): Local recorder state directory.
        smoke_result (Path | None): Optional evidence file for native smoke runs.

    Returns:
        int: Qt application exit code.
    """
    _checkpoint(smoke_result, "create-qt-application")
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    application = QApplication.instance() or QApplication(sys.argv)
    application.setApplicationName("FBW Recorder")
    application.setQuitOnLastWindowClosed(False)
    _checkpoint(smoke_result, "create-window-and-tray")
    client = RecorderClient(data_directory)
    controller = DesktopController(data_directory, client)
    window = MainWindow(controller)
    tray = QSystemTrayIcon(application.style().standardIcon(
        QStyle.StandardPixmap.SP_MediaPlay
    ), application)
    tray_menu = QMenu()
    show_action = QAction("Open FBW Recorder", tray_menu)
    quit_action = QAction("Exit", tray_menu)
    show_action.triggered.connect(window.showNormal)
    exit_state = {"requested": False}

    def request_exit() -> None:
        """Stop the recorder before closing the desktop process.

        Returns:
            None: Requests the normal stop command once.
        """
        exit_state["requested"] = True
        controller.stop_for_exit()

    def finish_failed_exit(message: str) -> None:
        """Close after a stop transport failure during explicit exit.

        Args:
            message (str): Failure detail, unused during shutdown.

        Returns:
            None: Exits only when the user requested application shutdown.
        """
        del message
        if exit_state["requested"]:
            application.exit(0)

    def exit_after_stop() -> None:
        """Exit the Qt event loop after the worker acknowledges stop.

        Returns:
            None: Requests a successful application exit.
        """
        if exit_state["requested"]:
            application.exit(0)

    quit_action.triggered.connect(request_exit)
    window.exit_requested.connect(request_exit)
    controller.stopped.connect(exit_after_stop)
    controller.operation_failed.connect(finish_failed_exit)
    tray_menu.addAction(show_action)
    tray_menu.addAction(quit_action)
    tray.setContextMenu(tray_menu)
    tray.setToolTip("FBW Recorder")
    tray_available = QSystemTrayIcon.isSystemTrayAvailable()
    if tray_available:
        tray.show()
    window.tray_available = tray_available
    _checkpoint(smoke_result, "show-native-window")
    hotkey_filter = NativeHotkeyFilter(controller.mark_incident)
    application.installNativeEventFilter(hotkey_filter)
    window.show()
    _checkpoint(smoke_result, "register-global-hotkey")
    window_id = int(window.winId())
    hotkey_state = {
        "registered": register_incident_hotkey(window_id, "Ctrl+Shift+F9")
    }

    def update_global_hotkey(settings: object) -> None:
        """Apply the user's configured native Windows incident shortcut.

        Args:
            settings (object): Recorder settings with the hotkey field.

        Returns:
            None: Replaces the process global shortcut when supported.
        """
        if hotkey_state["registered"]:
            unregister_incident_hotkey(window_id)
        hotkey_value = getattr(settings, "hotkey", "")
        hotkey_state["registered"] = (
            register_incident_hotkey(window_id, str(hotkey_value))
        )

    controller.settings_changed.connect(update_global_hotkey)

    if smoke_result is not None:
        _checkpoint(smoke_result, "start-worker-and-qt-event-loop")
        _enable_smoke_exit(
            application, controller, window, smoke_result, hotkey_state["registered"]
        )

    try:
        return application.exec()
    finally:
        application.removeNativeEventFilter(hotkey_filter)
        if hotkey_state["registered"]:
            unregister_incident_hotkey(window_id)
        tray.hide()


def _enable_smoke_exit(application: QApplication, controller: DesktopController,
                       window: MainWindow, result_path: Path,
                       hotkey_registered: bool) -> None:
    """Start the real worker and exit through the normal stop command.

    Args:
        application (QApplication): Active Qt application.
        controller (DesktopController): Desktop application controller.
        window (MainWindow): Visible native application window.
        result_path (Path): Path to compact smoke evidence JSON.
        hotkey_registered (bool): Whether the initial native shortcut bound.

    Returns:
        None: Schedules start, status verification, stop and timeout handling.
    """
    state: dict[str, object] = {
        "status": "FAIL",
        "window_shown": window.isVisible(),
        "hotkey_registered": hotkey_registered,
        "poll_ok": False,
        "stop_acknowledged": False,
        "stop_semantics": "worker acknowledgment; shutdown continues asynchronously",
    }
    heartbeat = QTimer(application)
    last_tick = monotonic()
    ticks = 0
    longest_gap = 0.0

    def observe_heartbeat() -> None:
        """Measure Qt timer delivery while the normal startup runs.

        Returns:
            None: Update the bounded smoke responsiveness summary.
        """
        nonlocal last_tick, ticks, longest_gap
        now = monotonic()
        longest_gap = max(longest_gap, now - last_tick)
        last_tick = now
        ticks += 1
        state["qt_heartbeat_samples"] = ticks
        state["qt_longest_delivery_gap_ms"] = longest_gap * 1000

    def on_failure(detail: str) -> None:
        """Record asynchronous worker errors in smoke evidence.

        Args:
            detail (str): User-safe worker failure description.

        Returns:
            None: Preserves failure context for the native smoke report.
        """
        if not state["stop_acknowledged"]:
            state["error"] = detail

    def on_status(value: object) -> None:
        """Recognize a successful IPC status poll and stop the worker.

        Args:
            value (object): Status response from the recorder.

        Returns:
            None: Requests normal stop after the first valid status response.
        """
        if isinstance(value, dict) and isinstance(value.get("recorder_pid"), int):
            if not state["poll_ok"]:
                state["poll_ok"] = True
                state.pop("error", None)
                controller.stop_for_exit()
        elif isinstance(value, dict):
            state["status_fields"] = sorted(value)
        else:
            state["status_type"] = type(value).__name__

    def on_stopped() -> None:
        """Write smoke evidence after a successful stop acknowledgement.

        Returns:
            None: Saves evidence and exits the Qt process.
        """
        state["stop_acknowledged"] = True
        state.pop("error", None)
        state["status"] = "PASS" if state["poll_ok"] and state["window_shown"] else "FAIL"
        result_path.parent.mkdir(parents=True, exist_ok=True)
        result_path.write_text(json.dumps(state), encoding="utf-8")
        application.exit(0)

    def on_timeout() -> None:
        """Write bounded failure evidence and exit.

        Returns:
            None: Saves the observed checks and exits the Qt process.
        """
        if not state["stop_acknowledged"]:
            result_path.parent.mkdir(parents=True, exist_ok=True)
            result_path.write_text(json.dumps(state), encoding="utf-8")
            application.exit(1)

    controller.status_changed.connect(on_status)
    controller.operation_failed.connect(on_failure)
    controller.stopped.connect(on_stopped)
    heartbeat.timeout.connect(observe_heartbeat)
    heartbeat.start(SMOKE_HEARTBEAT_MS)
    QTimer.singleShot(SMOKE_TIMEOUT_MS, on_timeout)
    controller.start_recording()
