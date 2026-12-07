# Project: FBW Recorder
# Repository: https://github.com/klusik/fbw_recorder
# File: tests/unit/collectors/test_simconnect_transport.py
# Module Type: Unit Test
# Purpose: Verify the serial read-only SimConnect transport with native doubles.
# Responsibilities: Cover OPEN identity, HRESULTs, bounded packets, QUIT, and ownership.
# Author: Rudolf Klusal
# License: GPL-3.0-only
# Adapted test fixtures from PHP Gallery, commit 1888993de210d998c9ce11a31b3b2f2064b4df78.
# Original tests are MIT licensed; see THIRD_PARTY_NOTICES.md for attribution.
"""Exercise SimConnect transport through local ctypes packet fixtures."""

import ctypes
from collections.abc import Callable
import math
from pathlib import Path
import struct
import threading

import pytest

from fbw_recorder.collectors import simconnect_transport as transport_module
from fbw_recorder.collectors.simconnect_loader import LoadedSimConnectLibrary
from fbw_recorder.collectors.simconnect_transport import (
    SimConnectTransport,
    SimConnectTransportError,
)


class _NativeFunction:
    """Represent a ctypes export with mutable signature metadata."""

    def __init__(self, callback: Callable[..., int]) -> None:
        """Store the fake native implementation and blank signature slots.

        Args:
            callback (Callable[..., int]): Python implementation of one export.

        Returns:
            None: The export is ready for transport signature configuration.
        """
        self.callback = callback
        self.argtypes: list[object] | None = None
        self.restype: object | None = None

    def __call__(self, *arguments: object) -> int:
        """Forward an SDK call to its deterministic native double.

        Args:
            arguments (object): Values passed to the SDK export in native order.

        Returns:
            int: The configured native HRESULT result.
        """
        return self.callback(*arguments)


class _FakeSimConnectDLL:
    """Queue real-shaped SDK packets and record calls on one test thread."""

    def __init__(self, server: str = "KittyHawk", major: int = 11) -> None:
        """Prepare exports for one simulator OPEN response.

        Args:
            server (str): OPEN server name from the selected simulator family.
            major (int): Application version major for the OPEN packet.

        Returns:
            None: The fake DLL has a persistent packet queue and call ledger.
        """
        self.server = server
        self.major = major
        self.queue: list[tuple[object, int]] = []
        self.calls: list[tuple[str, tuple[object, ...]]] = []
        self.packet_id = 0
        self.close_calls = 0
        self.open_result = 0
        self.add_result = 0
        self.open_without_packet = False
        self.SimConnect_Open = _NativeFunction(self._open)
        self.SimConnect_Close = _NativeFunction(self._close)
        self.SimConnect_CallDispatch = _NativeFunction(self._dispatch)
        self.SimConnect_AddToDataDefinition = _NativeFunction(self._add_definition)
        self.SimConnect_RequestDataOnSimObject = _NativeFunction(self._request_data)
        self.SimConnect_GetLastSentPacketID = _NativeFunction(self._last_packet_id)

    def _open(self, output_handle: object, *arguments: object) -> int:
        """Return a native handle and optionally enqueue its OPEN packet.

        Args:
            output_handle (object): C by-reference output slot for the handle.
            arguments (object): Client name and optional SDK window parameters.

        Returns:
            int: The configured Open HRESULT.
        """
        self.calls.append(("open", arguments))
        if self.open_result < 0:
            return self.open_result
        ctypes.cast(output_handle, ctypes.POINTER(ctypes.c_void_p))[0] = (
            ctypes.c_void_p(77)
        )
        if not self.open_without_packet:
            self.enqueue_open(self.server, self.major)
        return 0

    def _close(self, handle: object) -> int:
        """Count one close request and return success.

        Args:
            handle (object): Opaque handle supplied by the transport.

        Returns:
            int: Successful close HRESULT.
        """
        self.close_calls += 1
        self.calls.append(("close", (handle,)))
        return 0

    def _dispatch(
        self,
        handle: object,
        callback_pointer: object,
        context: object,
    ) -> int:
        """Deliver one queued SDK packet through the configured callback.

        Args:
            handle (object): Opaque handle supplied by the transport.
            callback_pointer (object): Native callback address.
            context (object): Unused SDK callback context.

        Returns:
            int: Successful dispatch HRESULT.
        """
        self.calls.append(("dispatch", (handle, context)))
        if not self.queue:
            return 0
        packet, size = self.queue.pop(0)
        callback_type = self.SimConnect_CallDispatch.argtypes[1]
        native_callback = callback_type.from_param(callback_pointer)
        callback = ctypes.cast(native_callback, callback_type)
        callback(
            ctypes.cast(
                ctypes.pointer(packet),
                ctypes.POINTER(transport_module._ReceiveHeader),
            ),
            size,
            None,
        )
        return 0

    def _add_definition(self, handle: object, *arguments: object) -> int:
        """Record a local read definition without any simulator writes.

        Args:
            handle (object): Opaque handle supplied by the transport.
            arguments (object): Definition identity and SimVar metadata.

        Returns:
            int: Configured HRESULT for the SDK definition call.
        """
        self.calls.append(("add_definition", (handle, *arguments)))
        return self.add_result

    def _request_data(self, handle: object, *arguments: object) -> int:
        """Record one periodic simulator data request.

        Args:
            handle (object): Opaque handle supplied by the transport.
            arguments (object): Request and object IDs plus SDK period fields.

        Returns:
            int: Successful data request HRESULT.
        """
        self.calls.append(("request_data", (handle, *arguments)))
        return 0

    def _last_packet_id(self, handle: object, output_packet_id: object) -> int:
        """Write the next fake send packet identity.

        Args:
            handle (object): Opaque handle supplied by the transport.
            output_packet_id (object): C by-reference packet identity slot.

        Returns:
            int: Successful packet identity HRESULT.
        """
        del handle
        self.packet_id += 1
        ctypes.cast(output_packet_id, ctypes.POINTER(ctypes.c_uint32))[0] = (
            ctypes.c_uint32(self.packet_id)
        )
        return 0

    def enqueue_open(self, server: str, major: int) -> None:
        """Append a correctly sized OPEN packet to the callback queue.

        Args:
            server (str): Server name represented by the packet.
            major (int): Application version major.

        Returns:
            None: The packet remains alive until the fake dispatches it.
        """
        packet = transport_module._ReceiveOpen()
        packet.dwSize = ctypes.sizeof(packet)
        packet.dwVersion = 1
        packet.dwID = transport_module.SIMCONNECT_RECV_ID_OPEN
        packet.szApplicationName = server.encode("ascii")
        packet.dwApplicationVersionMajor = major
        packet.dwApplicationVersionMinor = 0
        packet.dwApplicationBuildMajor = 282174
        packet.dwApplicationBuildMinor = 999
        packet.dwSimConnectVersionMajor = 11
        packet.dwSimConnectVersionMinor = 0
        packet.dwSimConnectBuildMajor = 62651
        packet.dwSimConnectBuildMinor = 3
        self.queue.append((packet, ctypes.sizeof(packet)))

    def enqueue_header(self, receive_id: int, declared_size: int | None = None) -> None:
        """Append a minimal header packet for QUIT or foreign-ID coverage.

        Args:
            receive_id (int): SDK packet identifier.
            declared_size (int | None): Optional SDK size override.

        Returns:
            None: The packet remains alive until dispatch.
        """
        packet = transport_module._ReceiveHeader()
        packet.dwSize = declared_size or ctypes.sizeof(packet)
        packet.dwVersion = 1
        packet.dwID = receive_id
        self.queue.append((packet, ctypes.sizeof(packet)))

    def enqueue_exception(
        self,
        exception_code: int,
        send_id: int,
        index: int = 0,
    ) -> None:
        """Append one native exception packet with send attribution.

        Args:
            exception_code (int): SDK exception enum value.
            send_id (int): Native send identity from GetLastSentPacketID.
            index (int): SDK argument index associated with the exception.

        Returns:
            None: The packet remains alive until the fake dispatches it.
        """
        packet = transport_module._ReceiveException()
        packet.dwSize = ctypes.sizeof(packet)
        packet.dwVersion = 1
        packet.dwID = transport_module.SIMCONNECT_RECV_ID_EXCEPTION
        packet.dwException = exception_code
        packet.dwSendID = send_id
        packet.dwIndex = index
        self.queue.append((packet, ctypes.sizeof(packet)))

    def enqueue_simobject_data(
        self,
        request_id: int,
        definition_id: int,
        definition_count: int,
        payload: bytes,
    ) -> None:
        """Append a real-layout user-object data response.

        Args:
            request_id (int): Client request identity.
            definition_id (int): Registered data definition identity.
            definition_count (int): Number of fixed-size values in the payload.
            payload (bytes): Raw bytes following the SDK receive header.

        Returns:
            None: One complete native-shaped response enters the queue.
        """
        header_size = ctypes.sizeof(transport_module._ReceiveSimobjectData)
        packet_size = header_size + len(payload)
        packet = ctypes.create_string_buffer(packet_size)
        struct.pack_into(
            "<10I",
            packet,
            0,
            packet_size,
            1,
            transport_module.SIMCONNECT_RECV_ID_SIMOBJECT_DATA,
            request_id,
            0,
            definition_id,
            0,
            1,
            1,
            definition_count,
        )
        ctypes.memmove(ctypes.addressof(packet) + header_size, payload, len(payload))
        self.queue.append((packet, packet_size))


class _Clock:
    """Advance handshake time only when the injected sleeper is called."""

    def __init__(self) -> None:
        """Start the deterministic monotonic test clock at zero.

        Returns:
            None: The fixture can now measure bounded timeout behavior.
        """
        self.now = 0.0

    def read(self) -> float:
        """Return current fake monotonic time.

        Returns:
            float: Current fake seconds.
        """
        return self.now

    def sleep(self, duration: float) -> None:
        """Advance fake time by the bounded transport wait.

        Args:
            duration (float): Requested wait in seconds.

        Returns:
            None: Fake time advances without a real sleep.
        """
        self.now += duration


def _library(dll: _FakeSimConnectDLL) -> LoadedSimConnectLibrary:
    """Return explicit metadata for a synthetic, already-loaded DLL.

    Args:
        dll (_FakeSimConnectDLL): Export fixture owned by one test.

    Returns:
        LoadedSimConnectLibrary: Safe synthetic provenance for transport tests.
    """
    return LoadedSimConnectLibrary(
        Path("synthetic/SimConnect.dll"),
        "synthetic test fixture",
        "x64",
        "10.0.62651.3",
        "b" * 64,
        dll,
    )


def _connected_transport(
    monkeypatch: pytest.MonkeyPatch,
    dll: _FakeSimConnectDLL,
    clock: _Clock | None = None,
) -> SimConnectTransport:
    """Open a transport using an injected local native fixture.

    Args:
        monkeypatch (pytest.MonkeyPatch): Isolate the explicit resolver seam.
        dll (_FakeSimConnectDLL): Fake DLL serving the OPEN response.
        clock (_Clock | None): Optional deterministic monotonic clock.

    Returns:
        SimConnectTransport: Open connection on the current owner thread.
    """
    path = Path("synthetic/SimConnect.dll")
    monkeypatch.setattr(transport_module, "resolve_simconnect_library", lambda _path: path)
    fake_clock = clock or _Clock()
    result = SimConnectTransport(
        library_path=path,
        library_loader=lambda _path: _library(dll),
        clock=fake_clock.read,
        sleeper=fake_clock.sleep,
        windows_supported=True,
    )
    result.open()
    return result


@pytest.mark.parametrize(
    ("server", "major", "generation"),
    (("KittyHawk", 11, 2020), ("SunRise", 12, 2024)),
)
def test_open_packet_identifies_both_msfs_generations(
    monkeypatch: pytest.MonkeyPatch,
    server: str,
    major: int,
    generation: int,
) -> None:
    """Use actual OPEN packet metadata for MSFS 2020 and 2024 identity.

    Args:
        monkeypatch (pytest.MonkeyPatch): Isolate resolver to the fake runtime.
        server (str): Synthetic SimConnect server name.
        major (int): Application version major included in OPEN.
        generation (int): Expected simulator generation.

    Returns:
        None: Identity agrees with the server name and version evidence.
    """
    dll = _FakeSimConnectDLL(server, major)

    connection = _connected_transport(monkeypatch, dll)

    assert connection.connected
    assert connection.identity is not None
    assert connection.identity.generation == generation
    assert connection.identity.simulator_name == f"Microsoft Flight Simulator {generation}"
    assert len([name for name, _args in dll.calls if name == "request_data"]) == 2
    connection.close()


def test_quit_disconnects_and_rejects_another_native_owner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Treat QUIT as loss and enforce one thread for all handle operations.

    Args:
        monkeypatch (pytest.MonkeyPatch): Isolate the synthetic library resolver.

    Returns:
        None: QUIT raises and a second thread cannot use the same handle.
    """
    dll = _FakeSimConnectDLL()
    connection = _connected_transport(monkeypatch, dll)
    dll.enqueue_header(transport_module.SIMCONNECT_RECV_ID_QUIT)

    with pytest.raises(SimConnectTransportError, match="QUIT"):
        connection.dispatch_available()

    failures: list[str] = []

    def close_from_second_thread() -> None:
        """Capture the single-owner rejection from another native thread.

        Returns:
            None: Records an error instead of leaking it across the test thread.
        """
        try:
            connection.close()
        except SimConnectTransportError as error:
            failures.append(str(error))

    worker = threading.Thread(target=close_from_second_thread)
    worker.start()
    worker.join(timeout=2.0)

    assert not worker.is_alive()
    assert failures and "one collector thread" in failures[0]
    connection.close()
    assert dll.close_calls == 1
    dll.server = "SunRise"
    dll.major = 12
    connection.open()
    assert connection.connected
    assert connection.identity is not None
    assert connection.identity.generation == 2024
    connection.close()


def test_native_open_hresult_keeps_known_failure_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Decode native E_INVALIDARG from a failed SimConnect_Open call.

    Args:
        monkeypatch (pytest.MonkeyPatch): Isolate library path resolution.

    Returns:
        None: The HRESULT and its known name survive transport error wrapping.
    """
    dll = _FakeSimConnectDLL()
    dll.open_result = -2147024809
    path = Path("synthetic/SimConnect.dll")
    monkeypatch.setattr(transport_module, "resolve_simconnect_library", lambda _path: path)
    connection = SimConnectTransport(
        library_path=path,
        library_loader=lambda _path: _library(dll),
        windows_supported=True,
    )

    with pytest.raises(SimConnectTransportError, match="0x80070057.*E_INVALIDARG"):
        connection.open()


def test_async_native_exception_keeps_sdk_code_and_operation_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Preserve native SDK exception identity without stopping other dispatch.

    Args:
        monkeypatch (pytest.MonkeyPatch): Isolate the synthetic library resolver.

    Returns:
        None: Exception code and send attribution remain visible to diagnostics.
    """
    dll = _FakeSimConnectDLL()
    connection = _connected_transport(monkeypatch, dll)
    dll.enqueue_exception(7, 0, 3)

    connection.dispatch_available()

    assert "exception 7 NAME_UNRECOGNIZED" in connection.last_exception
    assert "send=0, index=3" in connection.last_exception
    assert connection.connected
    connection.close()


def test_truncated_and_unrelated_packets_are_bounded_and_ignored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reject truncated data and ignore foreign packet IDs without overreads.

    Args:
        monkeypatch (pytest.MonkeyPatch): Isolate synthetic runtime resolution.

    Returns:
        None: Malformed packets are counted and unrelated SDK IDs are harmless.
    """
    dll = _FakeSimConnectDLL()
    connection = _connected_transport(monkeypatch, dll)
    dll.enqueue_header(transport_module.SIMCONNECT_RECV_ID_SIMOBJECT_DATA, 4096)
    dll.enqueue_header(999)

    connection.dispatch_available()

    assert connection.malformed_packets == 1
    assert connection.last_exception == ""
    assert connection.connected
    connection.close()


def test_actual_user_object_title_and_numeric_frames_decode_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Decode only requested TITLE and numeric payload layouts for the user object.

    Args:
        monkeypatch (pytest.MonkeyPatch): Isolate the fake runtime resolver.

    Returns:
        None: Valid title and telemetry are retained with invalid numeric values.
    """
    dll = _FakeSimConnectDLL()
    connection = _connected_transport(monkeypatch, dll)
    title = b"FlyByWire Airbus A320neo\0".ljust(256, b"\0")
    dll.enqueue_simobject_data(
        transport_module.SIMCONNECT_TITLE_REQUEST_ID,
        transport_module.SIMCONNECT_TITLE_DEFINITION_ID,
        1,
        title,
    )
    values = (52.0, 4.0, 30000.0, 250.0, 270.0, 240.0, 90.0, float("nan"), 1234.0)
    dll.enqueue_simobject_data(
        transport_module.SIMCONNECT_TELEMETRY_REQUEST_ID,
        transport_module.SIMCONNECT_TELEMETRY_DEFINITION_ID,
        transport_module.SIMCONNECT_TELEMETRY_VARIABLE_COUNT,
        struct.pack("<9d", *values),
    )

    connection.dispatch_available()

    assert connection.latest_title == "FlyByWire Airbus A320neo"
    assert connection.latest_telemetry is not None
    assert connection.latest_telemetry[:7] == values[:7]
    assert math.isnan(connection.latest_telemetry[7])
    assert connection.latest_telemetry[8] == 1234.0
    assert connection.telemetry_sequence == 1
    connection.close()


def test_open_timeout_uses_injected_clock_and_closes_partial_handle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Bound a missing OPEN handshake without sleeping on the hosted runner.

    Args:
        monkeypatch (pytest.MonkeyPatch): Isolate fake DLL resolution.

    Returns:
        None: Timeout is within its declared deadline and releases its handle.
    """
    clock = _Clock()
    dll = _FakeSimConnectDLL()
    dll.open_without_packet = True
    path = Path("synthetic/SimConnect.dll")
    monkeypatch.setattr(transport_module, "resolve_simconnect_library", lambda _path: path)
    connection = SimConnectTransport(
        library_path=path,
        library_loader=lambda _path: _library(dll),
        clock=clock.read,
        sleeper=clock.sleep,
        windows_supported=True,
    )

    with pytest.raises(SimConnectTransportError, match="handshake timed out"):
        connection.open()

    assert clock.now <= transport_module.SIMCONNECT_RESPONSE_TIMEOUT_SECONDS
    assert dll.close_calls == 1
