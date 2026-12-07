# Project: FBW Recorder
# Repository: https://github.com/klusik/fbw_recorder
# File: src/fbw_recorder/application/hotkey.py
# Module Type: Application
# Purpose: Integrate the configured incident shortcut on Windows.
# Responsibilities: Register and release the native global hotkey.
# Author: Rudolf Klusal
# License: GPL-3.0-only
"""Native Windows hotkey integration with a portable no-op fallback."""

import ctypes
import sys
from collections.abc import Callable

from PySide6.QtCore import QByteArray, QAbstractNativeEventFilter

HOTKEY_ID = 0x6B01
"""Type: int; Units: Windows hotkey identifier; Scope: this process.
Consumers: NativeHotkeyFilter.
Rationale: A stable identifier in the Win32 application range routes messages.
"""
WM_HOTKEY = 0x0312
"""Type: int; Units: Windows message code; Scope: native event filter.
Consumers: NativeHotkeyFilter.nativeEventFilter.
Rationale: Windows defines this message for registered global shortcuts.
"""
MODIFIER_ALT = 0x0001
MODIFIER_CONTROL = 0x0002
MODIFIER_SHIFT = 0x0004
VIRTUAL_KEY_F1 = 0x70
VIRTUAL_KEY_ZERO = 0x30
VIRTUAL_KEY_A = 0x41
FUNCTION_KEY_COUNT = 12
# Type: int; Units: Win32 constants; Scope: global hotkey parsing.
# Consumers: register_incident_hotkey. Rationale: Avoid unnamed key codes.
WINDOWS_NATIVE_EVENT_TYPES = frozenset({
    b"windows_generic_MSG",
    b"windows_dispatcher_MSG",
})
# Type: frozenset[bytes]. Units: Qt native event names. Scope: Win32 filter.
# Consumers: NativeHotkeyFilter.nativeEventFilter. Rationale: Only these Qt
# Windows event kinds carry a Win32 MSG structure.

_REGISTER_HOTKEY: Callable[[int, int, int, int], int] | None = None
_UNREGISTER_HOTKEY: Callable[[int, int], int] | None = None
if sys.platform == "win32":
    _USER32 = ctypes.WinDLL("user32", use_last_error=True)
    _REGISTER_HOTKEY = _USER32.RegisterHotKey
    _REGISTER_HOTKEY.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_uint,
        ctypes.c_uint,
    ]
    _REGISTER_HOTKEY.restype = ctypes.c_int
    _UNREGISTER_HOTKEY = _USER32.UnregisterHotKey
    _UNREGISTER_HOTKEY.argtypes = [ctypes.c_void_p, ctypes.c_int]
    _UNREGISTER_HOTKEY.restype = ctypes.c_int


class NativeMessage(ctypes.Structure):
    """Represent the stable leading fields of the Windows MSG structure."""

    _fields_ = [
        ("window", ctypes.c_void_p),
        ("message", ctypes.c_uint),
        ("wparam", ctypes.c_size_t),
        ("lparam", ctypes.c_ssize_t),
    ]


class NativeHotkeyFilter(QAbstractNativeEventFilter):
    """Receive the native registered incident shortcut on Windows."""

    def __init__(self, on_activated: Callable[[], None]) -> None:
        """Initialize native event filtering.

        Args:
            on_activated (Callable[[], None]): GUI-thread incident action.

        Returns:
            None: Creates the callback-backed native event filter.
        """
        super().__init__()
        self._on_activated = on_activated

    def nativeEventFilter(self, event_type: QByteArray | bytes,
                          message: object) -> tuple[bool, int]:
        """Route a Windows hotkey message to the application.

        Args:
            event_type (QByteArray | bytes): Qt native event type identifier.
            message (object): Shiboken native pointer to a platform message.

        Returns:
            tuple[bool, int]: Whether the message was handled and result code.
        """
        if (
            sys.platform != "win32"
            or bytes(event_type) not in WINDOWS_NATIVE_EVENT_TYPES
        ):
            return False, 0
        try:
            message_address = int(message)
        except (TypeError, ValueError, OverflowError):
            return False, 0
        if message_address == 0:
            return False, 0
        native_message = ctypes.cast(
            message_address, ctypes.POINTER(NativeMessage)
        ).contents
        if native_message.message == WM_HOTKEY and native_message.wparam == HOTKEY_ID:
            self._on_activated()
            return True, 0
        return False, 0


def register_incident_hotkey(window_id: int, hotkey: str) -> bool:
    """Register a modifier plus function, letter or digit shortcut.

    Args:
        window_id (int): Native window handle owned by the application.
        hotkey (str): User configured shortcut string.

    Returns:
        bool: True when registered on Windows, otherwise False.
    """
    if sys.platform != "win32" or _REGISTER_HOTKEY is None:
        return False
    parsed_hotkey = _parse_hotkey(hotkey)
    if parsed_hotkey is None:
        return False
    modifier_bits, virtual_key = parsed_hotkey
    return bool(_REGISTER_HOTKEY(
        window_id, HOTKEY_ID, modifier_bits, virtual_key
    ))


def _parse_hotkey(hotkey: str) -> tuple[int, int] | None:
    """Resolve an ASCII modifier combination to Win32 modifier and key codes.

    Args:
        hotkey (str): Shortcut in Ctrl+Shift+F9 style notation.

    Returns:
        tuple[int, int] | None: Modifier flags and virtual key, or None when
            the shortcut is outside the supported ASCII grammar.
    """
    if not hotkey.isascii():
        return None
    keys = [part.strip().lower() for part in hotkey.split("+")]
    if len(keys) < 2 or not all(keys):
        return False
    modifier_codes = {
        "ctrl": MODIFIER_CONTROL,
        "control": MODIFIER_CONTROL,
        "shift": MODIFIER_SHIFT,
        "alt": MODIFIER_ALT,
    }
    modifier_bits = 0
    for modifier in keys[:-1]:
        if modifier not in modifier_codes:
            return False
        modifier_bits |= modifier_codes[modifier]
    key_name = keys[-1]
    if len(key_name) == 1 and key_name.isalpha():
        virtual_key = VIRTUAL_KEY_A + ord(key_name.upper()) - ord("A")
    elif len(key_name) == 1 and key_name.isdigit():
        virtual_key = VIRTUAL_KEY_ZERO + int(key_name)
    elif key_name.startswith("f") and key_name[1:].isdigit():
        function_number = int(key_name[1:])
        if not 1 <= function_number <= FUNCTION_KEY_COUNT:
            return False
        virtual_key = VIRTUAL_KEY_F1 + function_number - 1
    else:
        return False
    return modifier_bits, virtual_key


def unregister_incident_hotkey(window_id: int) -> None:
    """Release the process hotkey on Windows.

    Args:
        window_id (int): Native window handle used for registration.

    Returns:
        None: Releases the native shortcut if running on Windows.
    """
    if sys.platform == "win32" and _UNREGISTER_HOTKEY is not None:
        _UNREGISTER_HOTKEY(window_id, HOTKEY_ID)
