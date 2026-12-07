# Project: FBW Recorder
# Repository: https://github.com/klusik/fbw_recorder
# File: tests/gui/test_hotkey.py
# Module Type: GUI Test
# Purpose: Verify safe native Windows hotkey message handling.
# Responsibilities: Cover Qt event kinds, Shiboken pointers and Win32 signatures.
# Author: Rudolf Klusal
# License: GPL-3.0-only
"""Tests for the native Windows global-hotkey adapter."""

import ctypes
import sys

import pytest
from pytest import MonkeyPatch
from shiboken6 import VoidPtr
from PySide6.QtCore import QByteArray

from fbw_recorder.application import hotkey


@pytest.mark.parametrize(
    "event_type",
    (QByteArray(b"windows_generic_MSG"),
     QByteArray(b"windows_dispatcher_MSG")),
)
def test_filter_accepts_shiboken_pointer_for_windows_events(
    event_type: QByteArray,
    monkeypatch: MonkeyPatch,
) -> None:
    """Handle hotkey messages carried by supported Qt Windows event kinds.

    Args:
        event_type (QByteArray): Supported Qt Windows native event kind.
        monkeypatch (MonkeyPatch): Fixture to enable the Windows dispatch path.

    Returns:
        None: Asserts the callback fires once for a valid WM_HOTKEY message.
    """
    monkeypatch.setattr(hotkey.sys, "platform", "win32")
    message = hotkey.NativeMessage()
    message.message = hotkey.WM_HOTKEY
    message.wparam = hotkey.HOTKEY_ID
    callback_count = 0

    def activated() -> None:
        """Count callback delivery from the native filter.

        Returns:
            None: Increments one test-local callback count.
        """
        nonlocal callback_count
        callback_count += 1

    event_filter = hotkey.NativeHotkeyFilter(activated)
    native_pointer = VoidPtr(ctypes.addressof(message))
    assert event_filter.nativeEventFilter(event_type, native_pointer) == (True, 0)
    assert callback_count == 1


def test_filter_ignores_non_windows_event_types_before_pointer_conversion(
    monkeypatch: MonkeyPatch,
) -> None:
    """Ignore unrelated Qt event payloads without converting their pointers.

    Args:
        monkeypatch (MonkeyPatch): Fixture to emulate Windows filtering.

    Returns:
        None: Asserts unsupported event kinds are not interpreted as MSG data.
    """
    monkeypatch.setattr(hotkey.sys, "platform", "win32")
    event_filter = hotkey.NativeHotkeyFilter(lambda: None)
    assert event_filter.nativeEventFilter(b"xcb_generic_event_t", object()) == (
        False,
        0,
    )


def test_filter_rejects_null_native_message(monkeypatch: MonkeyPatch) -> None:
    """Reject a null Shiboken pointer for a supported Windows event kind.

    Args:
        monkeypatch (MonkeyPatch): Fixture to emulate Windows filtering.

    Returns:
        None: Asserts a null pointer does not get dereferenced.
    """
    monkeypatch.setattr(hotkey.sys, "platform", "win32")
    event_filter = hotkey.NativeHotkeyFilter(lambda: None)
    assert event_filter.nativeEventFilter(
        QByteArray(b"windows_generic_MSG"), VoidPtr(0)
    ) == (False, 0)


def test_hotkey_parser_rejects_non_ascii_keys() -> None:
    """Restrict user shortcut parsing to valid ASCII virtual-key notation.

    Returns:
        None: Asserts ASCII mapping and rejects Unicode lookalikes.
    """
    assert hotkey._parse_hotkey("Ctrl+Shift+F9") == (0x06, 0x78)
    assert hotkey._parse_hotkey("Ctrl+Shift+é") is None
    assert hotkey._parse_hotkey("Ctrl+Shift+F٩") is None


def test_hotkey_id_uses_win32_application_range() -> None:
    """Keep the application's identifier within RegisterHotKey's range.

    Returns:
        None: The identifier is a documented application ID.
    """
    assert 0 <= hotkey.HOTKEY_ID <= 0xBFFF


def test_user32_functions_use_pointer_sized_hwnd_signatures() -> None:
    """Keep Win32 calls explicitly typed for pointer-sized HWND handles.

    Returns:
        None: Checks the Windows signatures when running on Windows.
    """
    if sys.platform != "win32":
        assert hotkey._REGISTER_HOTKEY is None
        assert hotkey._UNREGISTER_HOTKEY is None
        return
    assert ctypes.sizeof(ctypes.c_void_p) == 8
    assert hotkey._REGISTER_HOTKEY is not None
    assert hotkey._UNREGISTER_HOTKEY is not None
    assert hotkey._REGISTER_HOTKEY.argtypes == [
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_uint,
        ctypes.c_uint,
    ]
    assert hotkey._UNREGISTER_HOTKEY.argtypes == [
        ctypes.c_void_p,
        ctypes.c_int,
    ]
