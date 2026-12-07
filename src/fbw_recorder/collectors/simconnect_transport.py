# Project: FBW Recorder
# Repository: https://github.com/klusik/fbw_recorder
# File: src/fbw_recorder/collectors/simconnect_transport.py
# Module Type: Native Transport
# Purpose: Own the serial read-only SimConnect SDK connection.
# Responsibilities: Bind ctypes callbacks, validate packets, and stream SimVars.
# Author: Rudolf Klusal
# License: GPL-3.0-only
# Adapted from PHP Gallery develop, commit 1888993de210d998c9ce11a31b3b2f2064b4df78.
# Original routines: simconnect_location.py SimulatorInfo.from_open, configure_functions,
# _sent, _pump, _dispatch_safe, _record_aircraft_packet, and dispatch; and
# simconnect_flight.py _send, _native_dispatch, _pump, open, and data validation.
# PHP Gallery upstream is MIT licensed; see THIRD_PARTY_NOTICES.md for attribution.
"""Maintain one single-owner read-only SimConnect stream."""

import ctypes
from dataclasses import dataclass
import os
import struct
import threading
import time
from collections.abc import Callable
from pathlib import Path

from fbw_recorder.collectors.simconnect_loader import (
    LoadedSimConnectLibrary,
    SimConnectLibraryAPI,
    SimConnectLibraryError,
    load_simconnect_library,
    resolve_simconnect_library,
)
from fbw_recorder.models.records import JsonObject

# Purpose: Bound the simulator OPEN identity handshake wait.
# Type: float. Units: seconds. Scope: one connection attempt.
# Consumers: SimConnectTransport.open. Rationale: No server may leave the handle unresponsive.
SIMCONNECT_RESPONSE_TIMEOUT_SECONDS = 2.5
# Purpose: Limit waiting between empty dispatch rounds during a handshake.
# Type: float. Units: seconds. Scope: one response wait.
# Consumers: SimConnectTransport._pump_until_open. Rationale: Keep idle CPU low.
SIMCONNECT_DISPATCH_INTERVAL_SECONDS = 0.01
# Purpose: Bound SDK messages dispatched during a single collector poll.
# Type: int. Units: packets. Scope: one dispatch drain.
# Consumers: SimConnectTransport.dispatch_available. Rationale: Limit callback work.
SIMCONNECT_DISPATCH_DRAIN_LIMIT = 64
# Purpose: Bound packet bytes accepted from the native callback.
# Type: int. Units: bytes. Scope: one SDK receive packet.
# Consumers: SimConnectTransport._validated_header. Rationale: Reject malformed oversized packets.
SIMCONNECT_MAX_PACKET_BYTES = 65536
# Purpose: Bound native send-ID attribution for asynchronous exceptions.
# Type: int. Units: sends. Scope: one SimConnect handle.
# Consumers: SimConnectTransport._send. Rationale: Retain recent causality without unbounded memory.
SIMCONNECT_SEND_HISTORY_LIMIT = 128
# Purpose: Identify this observer in the simulator's client list.
# Type: bytes. Units: UTF-8 bytes. Scope: one SDK connection.
# Consumers: SimConnectTransport.open. Rationale: Make read-only ownership explicit.
SIMCONNECT_CLIENT_NAME = b"FBW Recorder read-only diagnostics"
# Purpose: Keep request and definition IDs unique within the connection.
# Type: int. Units: SDK identifiers. Scope: one handle.
# Consumers: SimConnectTransport._register_definitions and _receive_data.
# Rationale: One title and one ordered core telemetry definition.
SIMCONNECT_TITLE_DEFINITION_ID = 400
SIMCONNECT_TITLE_REQUEST_ID = 401
SIMCONNECT_TELEMETRY_DEFINITION_ID = 300
SIMCONNECT_TELEMETRY_REQUEST_ID = 301
# Purpose: Select one-second SDK delivery for persistent telemetry.
# Type: int. Units: SIMCONNECT_PERIOD enum. Scope: title and telemetry requests.
# Consumers: SimConnectTransport._register_definitions. Rationale: Maintain a bounded useful sample cadence.
SIMCONNECT_PERIOD_SECOND = 4
# Purpose: Select FLOAT64 values for the ordered standard SimVar definition.
# Type: int. Units: SIMCONNECT_DATATYPE enum. Scope: numeric SimVars.
# Consumers: SimConnectTransport._register_definitions. Rationale: Preserve standard numeric precision.
SIMCONNECT_DATATYPE_FLOAT64 = 4
# Purpose: Select fixed STRING256 bytes for the aircraft TITLE definition.
# Type: int. Units: SIMCONNECT_DATATYPE enum. Scope: title identity request.
# Consumers: SimConnectTransport._register_definitions. Rationale: Match the SDK TITLE response layout.
SIMCONNECT_DATATYPE_STRING256 = 9
# Purpose: Bound the number of ordered telemetry values in the SDK packet.
# Type: int. Units: variables. Scope: one telemetry response.
# Consumers: SimConnectTransport._receive_data. Rationale: Validate the fixed payload shape.
SIMCONNECT_TELEMETRY_VARIABLE_COUNT = 9
# Purpose: Keep SDK request ordering aligned with the versioned registry.
# Type: tuple of byte name/unit pairs. Units: SDK identifiers. Scope: one request.
# Consumers: SimConnectTransport._register_definitions and telemetry consumers.
# Rationale: Fixed order matches the packet definition and registry version 1.
SIMCONNECT_STANDARD_VARIABLES = (
    (b"PLANE LATITUDE", b"degrees"),
    (b"PLANE LONGITUDE", b"degrees"),
    (b"PLANE ALTITUDE", b"feet"),
    (b"AIRSPEED INDICATED", b"knots"),
    (b"AIRSPEED TRUE", b"knots"),
    (b"GPS GROUND SPEED", b"knots"),
    (b"PLANE HEADING DEGREES TRUE", b"degrees"),
    (b"VERTICAL SPEED", b"feet per minute"),
    (b"SIMULATION TIME", b"seconds"),
)
SIMCONNECT_RECV_ID_EXCEPTION = 1
SIMCONNECT_RECV_ID_OPEN = 2
SIMCONNECT_RECV_ID_QUIT = 3
SIMCONNECT_RECV_ID_SIMOBJECT_DATA = 8
SIMCONNECT_EXCEPTION_NAME_UNRECOGNIZED = 7


class SimConnectTransportError(RuntimeError):
    """Report connection, callback, or native HRESULT failures."""


@dataclass(frozen=True, slots=True)
class SimulatorIdentity:
    """Hold simulator family, generation, and OPEN server versions."""

    server_name: str
    simulator_name: str
    family: str
    generation: int | None
    application_version: str
    simconnect_version: str


class _ReceiveHeader(ctypes.Structure):
    """Common DWORD header in every SimConnect receive packet."""

    _fields_ = [
        ("dwSize", ctypes.c_uint32),
        ("dwVersion", ctypes.c_uint32),
        ("dwID", ctypes.c_uint32),
    ]


class _ReceiveOpen(ctypes.Structure):
    """Packed OPEN packet with server name and API version components."""

    _pack_ = 1
    _layout_ = "ms"
    _fields_ = _ReceiveHeader._fields_ + [
        ("szApplicationName", ctypes.c_char * 256),
        ("dwApplicationVersionMajor", ctypes.c_uint32),
        ("dwApplicationVersionMinor", ctypes.c_uint32),
        ("dwApplicationBuildMajor", ctypes.c_uint32),
        ("dwApplicationBuildMinor", ctypes.c_uint32),
        ("dwSimConnectVersionMajor", ctypes.c_uint32),
        ("dwSimConnectVersionMinor", ctypes.c_uint32),
        ("dwSimConnectBuildMajor", ctypes.c_uint32),
        ("dwSimConnectBuildMinor", ctypes.c_uint32),
        ("dwReserved1", ctypes.c_uint32),
        ("dwReserved2", ctypes.c_uint32),
    ]


class _ReceiveException(ctypes.Structure):
    """Packed SDK asynchronous exception with originating send ID."""

    _pack_ = 1
    _layout_ = "ms"
    _fields_ = _ReceiveHeader._fields_ + [
        ("dwException", ctypes.c_uint32),
        ("dwSendID", ctypes.c_uint32),
        ("dwIndex", ctypes.c_uint32),
    ]


class _ReceiveSimobjectData(ctypes.Structure):
    """Fixed SimConnect data metadata preceding variable payload bytes."""

    _pack_ = 1
    _layout_ = "ms"
    _fields_ = _ReceiveHeader._fields_ + [
        ("dwRequestID", ctypes.c_uint32),
        ("dwObjectID", ctypes.c_uint32),
        ("dwDefineID", ctypes.c_uint32),
        ("dwFlags", ctypes.c_uint32),
        ("dwentrynumber", ctypes.c_uint32),
        ("dwoutof", ctypes.c_uint32),
        ("dwDefineCount", ctypes.c_uint32),
    ]


ReceivePointer = ctypes.POINTER(_ReceiveHeader)
SimConnectClock = Callable[[], float]
SimConnectSleeper = Callable[[float], None]
SimConnectLoader = Callable[[Path], LoadedSimConnectLibrary]


class SimConnectTransport:
    """Own one SDK handle and all native calls on a single serial thread."""

    def __init__(
        self,
        library_path: Path | None = None,
        library_loader: SimConnectLoader = load_simconnect_library,
        clock: SimConnectClock = time.monotonic,
        sleeper: SimConnectSleeper = time.sleep,
        windows_supported: bool | None = None,
    ) -> None:
        """Prepare an injectable native owner without loading the DLL.

        Args:
            library_path (Path | None): Explicit DLL override, if configured.
            library_loader (SimConnectLoader): Production or fixture DLL loader.
            clock (SimConnectClock): Monotonic clock used for all deadlines.
            sleeper (SimConnectSleeper): Bounded wait used during OPEN handshake.
            windows_supported (bool | None): Native-platform seam; defaults to
                the actual host platform.

        Returns:
            None: Initializes a closed, unbound connection owner.
        """
        self._library_path = library_path
        self._library_loader = library_loader
        self._clock = clock
        self._sleeper = sleeper
        self._windows_supported = (
            os.name == "nt" if windows_supported is None else windows_supported
        )
        self._owner_thread_id: int | None = None
        self._library: LoadedSimConnectLibrary | None = None
        self._library_error = ""
        self._handle = ctypes.c_void_p()
        self._callback: object | None = None
        self._identity: SimulatorIdentity | None = None
        self._latest_title = ""
        self._latest_telemetry: tuple[float, ...] | None = None
        self._telemetry_sequence = 0
        self._dispatch_sequence = 0
        self._send_phases: dict[int, str] = {}
        self._phase_errors: dict[str, str] = {}
        self._callback_error = ""
        self._connection_lost = False
        self._open_received = False
        self._closed_pending = False
        self._last_exception = ""
        self._malformed_packets = 0
        self._last_telemetry_monotonic_ns = 0

    @property
    def connected(self) -> bool:
        """Return whether the current handle completed its OPEN handshake.

        Returns:
            bool: True only for an open, identified native connection.
        """
        return bool(
            self._handle.value
            and self._open_received
            and not self._connection_lost
            and not self._closed_pending
        )

    @property
    def identity(self) -> SimulatorIdentity | None:
        """Return the identity most recently reported by the server.

        Returns:
            SimulatorIdentity | None: OPEN identity for the current handle.
        """
        return self._identity

    @property
    def latest_title(self) -> str:
        """Return the latest validated aircraft TITLE value.

        Returns:
            str: Empty until a valid user-aircraft title packet arrives.
        """
        return self._latest_title

    @property
    def latest_telemetry(self) -> tuple[float, ...] | None:
        """Return the latest validated ordered numeric SimVar frame.

        Returns:
            tuple[float, ...] | None: Latest frame, or None before first sample.
        """
        return self._latest_telemetry

    @property
    def telemetry_sequence(self) -> int:
        """Return the monotonically increasing frame sequence for this handle.

        Returns:
            int: Number of valid telemetry frames received on this connection.
        """
        return self._telemetry_sequence

    @property
    def last_telemetry_monotonic_ns(self) -> int:
        """Return the monotonic receipt time for the most recent core frame.

        Returns:
            int: Monotonic nanoseconds, or zero before any valid frame.
        """
        return self._last_telemetry_monotonic_ns

    @property
    def last_exception(self) -> str:
        """Return the most recent SDK exception description.

        Returns:
            str: Empty until an EXCEPTION packet has been received.
        """
        return self._last_exception

    @property
    def malformed_packets(self) -> int:
        """Return malformed or rejected packets observed on this handle.

        Returns:
            int: Rejected packet count.
        """
        return self._malformed_packets

    @property
    def phase_errors(self) -> dict[str, str]:
        """Return a defensive copy of asynchronous SDK exception attribution.

        Returns:
            dict[str, str]: Error descriptions indexed by definition/request phase.
        """
        return dict(self._phase_errors)

    @property
    def callback_error(self) -> str:
        """Return the most recent callback or connection error.

        Returns:
            str: Empty when no callback failure has occurred.
        """
        return self._callback_error

    def runtime_metadata(self) -> JsonObject:
        """Return actual loader state without opening or requiring the simulator.

        Returns:
            JsonObject: Bounded local DLL provenance and load status.
        """
        if self._library is not None:
            return self._library_metadata(self._library)
        return {
            "loaded": False,
            "origin": "",
            "path": "",
            "architecture": "unknown",
            "file_version": "",
            "sdk_version": "",
            "sha256": "",
            "reason": self._library_error or "SimConnect runtime has not been loaded.",
        }

    def ensure_library_loaded(self) -> LoadedSimConnectLibrary:
        """Load the resolved runtime once, before attempting a simulator handle.

        Returns:
            LoadedSimConnectLibrary: The actual DLL used by this transport.

        Raises:
            SimConnectTransportError: The platform or local runtime is unavailable.
        """
        self._claim_owner()
        if not self._windows_supported:
            self._library_error = "SimConnect native transport requires Windows."
            raise SimConnectTransportError(self._library_error)
        if self._library is not None:
            return self._library
        path = resolve_simconnect_library(self._library_path)
        if path is None:
            self._library_error = (
                "No SimConnect.dll found in allowed local roots; "
                "ambient PATH and current working directory are not searched."
            )
            raise SimConnectTransportError(self._library_error)
        try:
            self._library = self._library_loader(path)
        except (OSError, SimConnectLibraryError, ValueError) as error:
            self._library_error = str(error)
            raise SimConnectTransportError(self._library_error) from error
        self._library_error = ""
        return self._library

    def open(self) -> None:
        """Open one native handle, validate OPEN identity, and register reads.

        Returns:
            None: Starts the persistent title and standard SimVar requests.

        Raises:
            SimConnectTransportError: Native open, handshake, or core setup fails.
        """
        self._claim_owner()
        if self._closed_pending:
            self.close()
        if self._handle.value:
            raise SimConnectTransportError("A SimConnect handle is already open.")
        library = self.ensure_library_loaded()
        self._reset_connection_state()
        self._configure_callback(library.dll)
        try:
            result = library.dll.SimConnect_Open(
                ctypes.byref(self._handle),
                SIMCONNECT_CLIENT_NAME,
                None,
                0,
                None,
                0,
            )
        except (OSError, AttributeError, ctypes.ArgumentError) as error:
            if self._handle.value:
                try:
                    self.close()
                except SimConnectTransportError:
                    pass
            raise SimConnectTransportError(
                f"SimConnect_Open failed: {type(error).__name__}: {error}"
            ) from error
        if _hresult_failed(result) or not self._handle.value:
            failure = (
                _hresult_description(result)
                if _hresult_failed(result)
                else "SDK returned success without a native handle."
            )
            if self._handle.value:
                self.close()
            else:
                self._handle = ctypes.c_void_p()
            raise SimConnectTransportError(f"SimConnect_Open failed: {failure}")
        try:
            self._pump_until_open()
            if not self._open_received or self._identity is None:
                raise SimConnectTransportError(
                    "SimConnect OPEN identity handshake timed out."
                )
            self._register_definitions()
        except (
            OSError,
            AttributeError,
            ValueError,
            ctypes.ArgumentError,
            SimConnectTransportError,
        ) as error:
            try:
                self.close()
            except SimConnectTransportError:
                pass
            if isinstance(error, SimConnectTransportError):
                raise
            raise SimConnectTransportError(
                f"SimConnect setup failed: {type(error).__name__}: {error}"
            ) from error

    def dispatch_available(self) -> None:
        """Drain a bounded batch of queued responses on the owner thread.

        Returns:
            None: Updates only local identity and telemetry state.

        Raises:
            SimConnectTransportError: Dispatch fails or the server sends QUIT.
        """
        self._claim_owner()
        if not self.connected or self._library is None or self._callback is None:
            raise SimConnectTransportError("SimConnect connection is not open.")
        for _packet_index in range(SIMCONNECT_DISPATCH_DRAIN_LIMIT):
            before = self._dispatch_sequence
            try:
                result = self._library.dll.SimConnect_CallDispatch(
                    self._handle,
                    self._callback,
                    None,
                )
            except (OSError, AttributeError, ctypes.ArgumentError) as error:
                self._connection_lost = True
                raise SimConnectTransportError(
                    f"SimConnect_CallDispatch failed: {type(error).__name__}: {error}"
                ) from error
            if _hresult_failed(result):
                self._connection_lost = True
                raise SimConnectTransportError(
                    "SimConnect_CallDispatch failed: "
                    + _hresult_description(result)
                )
            if self._connection_lost:
                raise SimConnectTransportError(
                    self._callback_error or "SimConnect server sent QUIT."
                )
            if self._callback_error:
                raise SimConnectTransportError(self._callback_error)
            if self._dispatch_sequence == before:
                break

    def close(self) -> None:
        """Close this connection and retain ownership if native close fails.

        Returns:
            None: Releases the native handle when SimConnect confirms closure.

        Raises:
            SimConnectTransportError: Close fails; the handle remains attached.
        """
        self._claim_owner()
        if self._library is not None and self._handle.value:
            try:
                result = self._library.dll.SimConnect_Close(self._handle)
            except (OSError, AttributeError) as error:
                self._closed_pending = True
                raise SimConnectTransportError(
                    f"SimConnect_Close could not confirm release: {error}"
                ) from error
            if _hresult_failed(result):
                self._closed_pending = True
                raise SimConnectTransportError(
                    "SimConnect_Close failed: " + _hresult_description(result)
                )
        self._handle = ctypes.c_void_p()
        self._callback = None
        self._open_received = False
        self._connection_lost = False
        self._closed_pending = False
        self._identity = None
        self._latest_title = ""
        self._latest_telemetry = None
        self._telemetry_sequence = 0
        self._last_telemetry_monotonic_ns = 0
        self._send_phases.clear()
        self._phase_errors.clear()
        self._callback_error = ""

    def _claim_owner(self) -> None:
        """Require every handle operation to use its original serial thread.

        Returns:
            None: Claims the current thread on first native operation.

        Raises:
            SimConnectTransportError: Another thread attempts native ownership.
        """
        current_thread = threading.get_ident()
        if self._owner_thread_id is None:
            self._owner_thread_id = current_thread
        elif self._owner_thread_id != current_thread:
            raise SimConnectTransportError(
                "SimConnect handle calls must remain on one collector thread."
            )

    def _reset_connection_state(self) -> None:
        """Clear only per-handle identity and packet state before reconnect.

        Returns:
            None: The next OPEN packet starts a new connection identity record.
        """
        self._identity = None
        self._latest_title = ""
        self._latest_telemetry = None
        self._telemetry_sequence = 0
        self._dispatch_sequence = 0
        self._send_phases.clear()
        self._phase_errors.clear()
        self._callback_error = ""
        self._connection_lost = False
        self._open_received = False
        self._last_exception = ""
        self._malformed_packets = 0
        self._last_telemetry_monotonic_ns = 0

    def _configure_callback(self, dll: SimConnectLibraryAPI) -> None:
        """Create a retained native callback and set its exact SDK signature.

        Args:
            dll (SimConnectLibraryAPI): Loaded DLL to configure for dispatch.

        Returns:
            None: Stores the callback for the complete native handle lifetime.
        """
        callback_factory = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)
        callback_type = callback_factory(
            None,
            ctypes.POINTER(_ReceiveHeader),
            ctypes.c_uint32,
            ctypes.c_void_p,
        )
        self._callback = callback_type(self._dispatch_safe)
        dll.SimConnect_CallDispatch.argtypes = [
            ctypes.c_void_p,
            callback_type,
            ctypes.c_void_p,
        ]
        dll.SimConnect_CallDispatch.restype = ctypes.c_long

    def _pump_until_open(self) -> None:
        """Dispatch until OPEN identity or a bounded handshake deadline.

        Returns:
            None: Sets the OPEN identity through the receive callback.

        Raises:
            SimConnectTransportError: Dispatch fails, QUIT arrives, or deadline expires.
        """
        deadline = self._clock() + SIMCONNECT_RESPONSE_TIMEOUT_SECONDS
        while self._clock() < deadline:
            self._dispatch_batch()
            if self._open_received:
                return
            if self._connection_lost:
                raise SimConnectTransportError(
                    self._callback_error or "Simulator disconnected during OPEN."
                )
            if self._callback_error:
                raise SimConnectTransportError(self._callback_error)
            remaining = max(0.0, deadline - self._clock())
            self._sleeper(min(SIMCONNECT_DISPATCH_INTERVAL_SECONDS, remaining))

    def _dispatch_batch(self) -> None:
        """Dispatch up to the per-batch cap and stop on an empty native queue.

        Returns:
            None: Invokes callbacks for available SDK packets.

        Raises:
            SimConnectTransportError: Native dispatch returns a failed HRESULT.
        """
        if self._library is None or self._callback is None:
            raise SimConnectTransportError("SimConnect callback is not configured.")
        for _packet_index in range(SIMCONNECT_DISPATCH_DRAIN_LIMIT):
            before = self._dispatch_sequence
            try:
                result = self._library.dll.SimConnect_CallDispatch(
                    self._handle,
                    self._callback,
                    None,
                )
            except (OSError, AttributeError, ctypes.ArgumentError) as error:
                raise SimConnectTransportError(
                    f"SimConnect_CallDispatch failed: {type(error).__name__}: {error}"
                ) from error
            if _hresult_failed(result):
                raise SimConnectTransportError(
                    "SimConnect_CallDispatch failed: "
                    + _hresult_description(result)
                )
            if self._dispatch_sequence == before:
                break

    def _register_definitions(self) -> None:
        """Register title and numeric definitions with read-only requests.

        Returns:
            None: Starts periodic standard SimVar delivery.

        Raises:
            SimConnectTransportError: The required numeric definition is rejected.
        """
        title_error = ""
        try:
            self._send(
                "AddToDataDefinition",
                "definition:title",
                SIMCONNECT_TITLE_DEFINITION_ID,
                b"TITLE",
                None,
                SIMCONNECT_DATATYPE_STRING256,
                0.0,
                0xFFFFFFFF,
            )
            self._send(
                "RequestDataOnSimObject",
                "request:title",
                SIMCONNECT_TITLE_REQUEST_ID,
                SIMCONNECT_TITLE_DEFINITION_ID,
                0,
                SIMCONNECT_PERIOD_SECOND,
                0,
                0,
                0,
                0,
            )
        except (OSError, AttributeError) as error:
            title_error = str(error)
        for variable, units in SIMCONNECT_STANDARD_VARIABLES:
            self._send(
                "AddToDataDefinition",
                "definition:telemetry",
                SIMCONNECT_TELEMETRY_DEFINITION_ID,
                variable,
                units,
                SIMCONNECT_DATATYPE_FLOAT64,
                0.0,
                0xFFFFFFFF,
            )
        self._send(
            "RequestDataOnSimObject",
            "request:telemetry",
            SIMCONNECT_TELEMETRY_REQUEST_ID,
            SIMCONNECT_TELEMETRY_DEFINITION_ID,
            0,
            SIMCONNECT_PERIOD_SECOND,
            0,
            0,
            0,
            0,
        )
        if title_error:
            self._phase_errors["title"] = title_error

    def _send(self, name: str, phase: str, *arguments: object) -> None:
        """Call one native SDK export and retain recent exception attribution.

        Args:
            name (str): SimConnect export suffix.
            phase (str): Operation label stored against the SDK send ID.
            arguments (object): Ordered arguments after the native handle.

        Returns:
            None: Sends only the explicitly registered read requests.

        Raises:
            OSError: Native export returns a failed HRESULT.
        """
        if self._library is None:
            raise OSError("SimConnect DLL is not loaded.")
        function = getattr(self._library.dll, f"SimConnect_{name}")
        result = function(self._handle, *arguments)
        if _hresult_failed(result):
            raise OSError(
                f"SimConnect_{name} failed: {_hresult_description(result)}"
            )
        packet_id = ctypes.c_uint32()
        packet_result = self._library.dll.SimConnect_GetLastSentPacketID(
            self._handle,
            ctypes.byref(packet_id),
        )
        if not _hresult_failed(packet_result) and packet_id.value:
            self._send_phases[int(packet_id.value)] = phase
            while len(self._send_phases) > SIMCONNECT_SEND_HISTORY_LIMIT:
                oldest_id = next(iter(self._send_phases))
                del self._send_phases[oldest_id]

    def _dispatch_safe(
        self,
        packet: ReceivePointer,
        size: int,
        context: ctypes.c_void_p,
    ) -> None:
        """Contain callback exceptions before returning through the C ABI.

        Args:
            packet (ReceivePointer): Native packet pointer.
            size (int): Callback-provided byte size.
            context (ctypes.c_void_p): Unused native callback context.

        Returns:
            None: Stores callback failures on this native connection.
        """
        try:
            self._dispatch(packet, size, context)
        except Exception as error:
            self._callback_error = (
                f"SimConnect callback failed: {type(error).__name__}."
            )

    def _validated_header(
        self,
        packet: ReceivePointer,
        callback_size: int,
    ) -> _ReceiveHeader | None:
        """Validate callback pointer and SDK-declared receive size.

        Args:
            packet (ReceivePointer): Native receive packet pointer.
            callback_size (int): Available bytes reported by CallDispatch.

        Returns:
            _ReceiveHeader | None: Valid common header, or None when rejected.
        """
        if not packet or callback_size < ctypes.sizeof(_ReceiveHeader):
            self._malformed_packets += 1
            return None
        header = packet.contents
        if (
            header.dwSize < ctypes.sizeof(_ReceiveHeader)
            or header.dwSize > callback_size
            or header.dwSize > SIMCONNECT_MAX_PACKET_BYTES
        ):
            self._malformed_packets += 1
            return None
        return header

    def _dispatch(
        self,
        packet: ReceivePointer,
        callback_size: int,
        context: ctypes.c_void_p,
    ) -> None:
        """Route validated OPEN, QUIT, EXCEPTION, and object-data packets.

        Args:
            packet (ReceivePointer): Native receive packet pointer.
            callback_size (int): Available bytes reported by CallDispatch.
            context (ctypes.c_void_p): Unused native callback context.

        Returns:
            None: Updates per-handle identity, exception, and data state.
        """
        del context
        self._dispatch_sequence += 1
        header = self._validated_header(packet, callback_size)
        if header is None:
            return
        if header.dwID == SIMCONNECT_RECV_ID_OPEN:
            self._receive_open(packet, header.dwSize)
        elif header.dwID == SIMCONNECT_RECV_ID_QUIT:
            self._connection_lost = True
            self._callback_error = "Simulator sent the SimConnect QUIT packet."
        elif header.dwID == SIMCONNECT_RECV_ID_EXCEPTION:
            self._receive_exception(packet, header.dwSize)
        elif header.dwID == SIMCONNECT_RECV_ID_SIMOBJECT_DATA:
            self._receive_data(packet, header.dwSize)

    def _receive_open(self, packet: ReceivePointer, packet_size: int) -> None:
        """Parse a size-validated server OPEN packet and its version identity.

        Args:
            packet (ReceivePointer): Native OPEN packet.
            packet_size (int): Validated packet size in bytes.

        Returns:
            None: Sets this connection's server identity and handshake status.
        """
        if packet_size < ctypes.sizeof(_ReceiveOpen):
            self._malformed_packets += 1
            return
        opened = ctypes.cast(packet, ctypes.POINTER(_ReceiveOpen)).contents
        server_name = bytes(opened.szApplicationName).split(b"\0", 1)[0].decode(
            "utf-8",
            errors="replace",
        )[:256]
        identity = _simulator_identity(opened, server_name)
        self._identity = identity
        self._open_received = True

    def _receive_exception(self, packet: ReceivePointer, packet_size: int) -> None:
        """Record server exception code and its attributed operation phase.

        Args:
            packet (ReceivePointer): Native exception packet.
            packet_size (int): Validated packet size in bytes.

        Returns:
            None: Stores exception evidence without hiding its SDK code.
        """
        if packet_size < ctypes.sizeof(_ReceiveException):
            self._malformed_packets += 1
            return
        exception = ctypes.cast(packet, ctypes.POINTER(_ReceiveException)).contents
        phase = self._send_phases.get(int(exception.dwSendID), "unknown operation")
        exception_name, description = SIMCONNECT_EXCEPTION_DETAILS.get(
            int(exception.dwException),
            ("UNKNOWN", "No decoded meaning is available."),
        )
        self._last_exception = (
            f"SimConnect exception {int(exception.dwException)} {exception_name} "
            f"(phase={phase}, send={int(exception.dwSendID)}, "
            f"index={int(exception.dwIndex)}): {description}"
        )
        if phase in {"request:telemetry", "definition:telemetry"}:
            self._phase_errors["telemetry"] = self._last_exception
        elif phase in {"request:title", "definition:title"}:
            self._phase_errors["title"] = self._last_exception
        else:
            self._phase_errors["unknown"] = self._last_exception

    def _receive_data(self, packet: ReceivePointer, packet_size: int) -> None:
        """Validate user-object IDs and decode requested title/core values.

        Args:
            packet (ReceivePointer): Native simulation-object data packet.
            packet_size (int): Validated packet size in bytes.

        Returns:
            None: Accepts only complete, correctly identified request responses.
        """
        if packet_size < ctypes.sizeof(_ReceiveSimobjectData):
            self._malformed_packets += 1
            return
        metadata = ctypes.cast(
            packet,
            ctypes.POINTER(_ReceiveSimobjectData),
        ).contents
        payload_address = ctypes.addressof(metadata) + ctypes.sizeof(
            _ReceiveSimobjectData
        )
        payload_size = packet_size - ctypes.sizeof(_ReceiveSimobjectData)
        if metadata.dwFlags != 0 or metadata.dwentrynumber != 1 or metadata.dwoutof != 1:
            self._malformed_packets += 1
            return
        if metadata.dwRequestID == SIMCONNECT_TITLE_REQUEST_ID:
            expected_size = ctypes.sizeof(ctypes.c_char * 256)
            if (
                metadata.dwDefineID != SIMCONNECT_TITLE_DEFINITION_ID
                or metadata.dwDefineCount != 1
                or payload_size < expected_size
            ):
                self._malformed_packets += 1
                return
            title_buffer = ctypes.string_at(payload_address, expected_size)
            title = title_buffer.split(b"\0", 1)[0].decode(
                "utf-8",
                errors="replace",
            ).strip()
            self._latest_title = title[:256]
            return
        if metadata.dwRequestID != SIMCONNECT_TELEMETRY_REQUEST_ID:
            return
        expected_payload_size = SIMCONNECT_TELEMETRY_VARIABLE_COUNT * ctypes.sizeof(
            ctypes.c_double
        )
        if (
            metadata.dwDefineID != SIMCONNECT_TELEMETRY_DEFINITION_ID
            or metadata.dwDefineCount != SIMCONNECT_TELEMETRY_VARIABLE_COUNT
            or payload_size < expected_payload_size
        ):
            self._malformed_packets += 1
            return
        payload = ctypes.string_at(payload_address, expected_payload_size)
        values = struct.unpack(
            f"<{SIMCONNECT_TELEMETRY_VARIABLE_COUNT}d",
            payload,
        )
        self._latest_telemetry = values
        self._telemetry_sequence += 1
        self._last_telemetry_monotonic_ns = time.monotonic_ns()

    def _library_metadata(self, library: LoadedSimConnectLibrary) -> JsonObject:
        """Copy loaded library provenance as a JSON-safe diagnostic object.

        Args:
            library (LoadedSimConnectLibrary): Actual loaded DLL metadata.

        Returns:
            JsonObject: Actual origin, version, architecture, path, and SHA-256.
        """
        return {
            "loaded": True,
            "origin": library.origin,
            "path": str(library.path),
            "architecture": library.architecture,
            "file_version": library.file_version or "",
            "sdk_version": library.sdk_version or "",
            "sha256": library.sha256,
            "reason": "",
        }


def _simulator_identity(
    packet: _ReceiveOpen,
    server_name: str,
) -> SimulatorIdentity:
    """Interpret OPEN server and version evidence without guessing generations.

    Args:
        packet (_ReceiveOpen): Fully size-validated OPEN packet.
        server_name (str): Server name copied from the packet.

    Returns:
        SimulatorIdentity: Supported family and generation when evidence agrees.
    """
    folded = server_name.casefold()
    server_generation = {"kittyhawk": 2020, "sunrise": 2024}.get(folded)
    is_msfs = (
        server_generation is not None
        or "microsoft flight simulator" in folded
        or folded.startswith("msfs")
    )
    explicit_generations = [
        generation
        for generation in (2020, 2024)
        if str(generation) in folded
    ]
    if server_generation is not None:
        explicit_generations.append(server_generation)
    major = int(packet.dwApplicationVersionMajor)
    inferred_generation = {11: 2020, 12: 2024}.get(major)
    generation: int | None = None
    if not explicit_generations:
        generation = inferred_generation
    elif len(explicit_generations) == 1 and (
        inferred_generation is None
        or explicit_generations[0] == inferred_generation
    ):
        generation = explicit_generations[0]
    if major > 12 or any(
        str(year) in folded for year in range(2025, 2100)
    ):
        generation = None
    if not is_msfs:
        generation = None
    application_version = _version_string(
        packet.dwApplicationVersionMajor,
        packet.dwApplicationVersionMinor,
        packet.dwApplicationBuildMajor,
        packet.dwApplicationBuildMinor,
    )
    simconnect_version = _version_string(
        packet.dwSimConnectVersionMajor,
        packet.dwSimConnectVersionMinor,
        packet.dwSimConnectBuildMajor,
        packet.dwSimConnectBuildMinor,
    )
    simulator_name = (
        f"Microsoft Flight Simulator {generation}"
        if is_msfs and generation is not None
        else server_name or "unknown"
    )
    return SimulatorIdentity(
        server_name,
        simulator_name,
        "MSFS" if is_msfs else "unknown",
        generation,
        application_version,
        simconnect_version,
    )


def _version_string(major: int, minor: int, build_major: int, build_minor: int) -> str:
    """Format the four version DWORDs returned by the OPEN server packet.

    Args:
        major (int): Version major component.
        minor (int): Version minor component.
        build_major (int): Build major component.
        build_minor (int): Build minor component.

    Returns:
        str: Four dot-separated SDK-reported version components.
    """
    return f"{major}.{minor}.{build_major}.{build_minor}"


def _hresult_failed(value: int) -> bool:
    """Apply signed 32-bit HRESULT failure semantics.

    Args:
        value (int): HRESULT returned by a native SimConnect export.

    Returns:
        bool: True when the signed HRESULT is negative.
    """
    return ctypes.c_int32(int(value) & 0xFFFFFFFF).value < 0


def _hresult_description(value: int) -> str:
    """Describe a failed HRESULT without inventing simulator status.

    Args:
        value (int): Native HRESULT value.

    Returns:
        str: Hexadecimal and signed HRESULT values with a known status label.
    """
    code = int(value) & 0xFFFFFFFF
    name, description = {
        0x80004005: ("E_FAIL", "Unspecified native failure."),
        0x80070057: ("E_INVALIDARG", "The native API rejected an argument."),
        0x80070005: ("E_ACCESSDENIED", "The native API denied access."),
        0x80004001: ("E_NOTIMPL", "The native operation is unavailable."),
    }.get(code, ("UNKNOWN_HRESULT", "No decoded meaning is available."))
    return f"HRESULT 0x{code:08X} ({int(value)}, {name}): {description}"


SIMCONNECT_EXCEPTION_DETAILS: dict[int, tuple[str, str]] = {
    1: ("ERROR", "Unspecified simulator operation failure."),
    2: ("SIZE_MISMATCH", "The supplied data size differs from the SDK layout."),
    3: ("UNRECOGNIZED_ID", "A request, definition, event, or object ID is unknown."),
    4: ("UNOPENED", "The simulator connection is not open."),
    5: ("VERSION_MISMATCH", "The client DLL and simulator API versions differ."),
    SIMCONNECT_EXCEPTION_NAME_UNRECOGNIZED: (
        "NAME_UNRECOGNIZED",
        "A requested SimVar name or unit is not recognized.",
    ),
    18: ("INVALID_DATA_TYPE", "The requested SDK data type is invalid."),
    19: ("INVALID_DATA_SIZE", "The requested SDK data size is invalid."),
    20: ("DATA_ERROR", "The simulator rejected the data request."),
    26: ("ALREADY_SUBSCRIBED", "This connection already subscribes to an event."),
    27: ("INVALID_ENUM", "An SDK enum value is invalid."),
    28: ("DEFINITION_ERROR", "The simulator rejected the data definition."),
    29: ("DUPLICATE_ID", "An SDK identity was already registered."),
    30: ("DATUM_ID", "The simulator does not recognize this datum ID."),
    31: ("OUT_OF_BOUNDS", "An SDK operation parameter is outside its bounds."),
    45: ("INTERNAL", "The simulator reported an internal SDK failure."),
}
