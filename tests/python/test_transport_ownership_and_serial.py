from __future__ import annotations

import queue
import socket
import types

import numpy as np

from sensorarray_app.app.configuration import AppConfiguration
from sensorarray_app.constants import WIFI_CTRL_PORT, WIFI_DATA_PORT
from sensorarray_app.domain.models import CapacitanceFrame, CommandTransactionEvent, TransportEnvelope, TransportStateEvent
from sensorarray_app.protocol.ble_fragments import BleFragmentReassembler
from sensorarray_app.protocol.crc import crc32_reflected
from sensorarray_app.transport.serial_transport import (
    SerialDeviceIdentity,
    SerialTransport,
    _PID_OTG_CDC_DATA,
    _PID_OTG_VENDOR_BULK,
    _VID_ESPRESSIF,
)
from sensorarray_app.transport.wifi_udp_transport import WifiUdpTransport
from sensorarray_backend.core.runtime import BackendRuntime


def _mock_port_info(device: str, vid: int, pid: int, serial_number: str, location: str, interface: str = "", description: str = "USB Serial"):
    return types.SimpleNamespace(
        device=device,
        name=device.rsplit("/", 1)[-1],
        description=description,
        hwid=f"USB VID:PID={vid:04X}:{pid:04X} SER={serial_number} LOCATION={location}",
        vid=vid,
        pid=pid,
        serial_number=serial_number,
        location=location,
        manufacturer="SensorArray",
        product="SensorArray",
        interface=interface,
    )


def test_stale_owner_token_and_session_generation_ignored_before_reset() -> None:
    runtime = BackendRuntime(AppConfiguration())
    runtime.commands.begin_connection(1)
    runtime.commands.appliedMode = "VOLT"
    runtime.matrixStore.begin_connection(1, owner_token="owner-new")

    # Simulate active sessionGeneration=2, ownerToken="owner-new"
    runtime.transport.status["sessionGeneration"] = 2
    runtime.transport.status["ownerToken"] = "owner-new"

    stale_state = TransportStateEvent(
        source="ble",
        state="DISCONNECTED",
        message="old ble disconnected",
        sessionGeneration=1,
        ownerToken="owner-old",
    )
    runtime._handle_transport_state_event(stale_state)
    assert runtime.staleEventsDropped >= 1
    assert runtime.commands.appliedMode == "VOLT"

    stale_cmd = CommandTransactionEvent(
        commandType="mode",
        phase="accepted",
        requestId=77,
        state="accepted",
        oldValue="VOLT",
        requestedValue="CAP",
        sessionGeneration=1,
        ownerToken="owner-old",
    )
    runtime._handle_event(stale_cmd)
    assert runtime.commands.pendingMode is None


def test_frame_keeps_original_connection_generation_and_boot_id() -> None:
    runtime = BackendRuntime(AppConfiguration())
    runtime.transport.status["sessionGeneration"] = 2
    runtime.transport.status["connectionGeneration"] = 2
    runtime.transport.status["ownerToken"] = "owner-2"
    runtime.matrixStore.begin_connection(2, owner_token="owner-2")

    # Frame arrives stamped with old owner-1/conn-1 metadata after transport moved on
    vals = np.full(64, 5.0)
    frame = CapacitanceFrame(
        seq=12,
        timestampUs=12_000,
        rows=8,
        cells=64,
        generation=1,
        requestId=1,
        rowFreshMask=0xFF,
        primaryFreshMask=0xFF,
        secondaryFreshMask=0xFF,
        badStaleCount=0,
        badMixedCount=0,
        badInvalidCount=0,
        rawFixedValues=np.full(64, 5_000_000, dtype=np.int64),
        rawPfValues=vals,
        correctedPfValues=vals,
        validMask=np.ones(64, dtype=bool),
        sourceTransport="ble",
        sessionGeneration=1,
        connectionGeneration=1,
        bootId=4,
        ownerToken="owner-1",
        receivedTime=1.0,
        receivedMonotonicNs=1000,
    )
    runtime._handle_event(frame)
    # Rejected as stale & never re-stamped to connection 2 / owner-2 / boot 9
    assert frame.connectionGeneration == 1
    assert frame.bootId == 4
    assert frame.ownerToken == "owner-1"
    assert runtime.matrixStore.snapshot().seq is None


def test_serial_dual_cdc_classification_vanished_com_and_no_cross_board_fallback(monkeypatch) -> None:
    cdc0 = _mock_port_info(
        "/dev/ttyACM0",
        _VID_ESPRESSIF,
        _PID_OTG_CDC_DATA,
        "80B54ECDD9AC",
        "3-2:1.0",
        interface="SensorArray DATA CTRL",
    )
    cdc1 = _mock_port_info(
        "/dev/ttyACM1",
        _VID_ESPRESSIF,
        _PID_OTG_CDC_DATA,
        "80B54ECDD9AC",
        "3-2:1.2",
        interface="SensorArray debug",
    )
    bulk = _mock_port_info(
        "/dev/ttyUSB9",
        _VID_ESPRESSIF,
        _PID_OTG_VENDOR_BULK,
        "80B54ECDD9AC",
        "3-2:1.0",
        interface="SensorArray BULK",
    )
    other_board = _mock_port_info(
        "/dev/ttyACM2",
        _VID_ESPRESSIF,
        _PID_OTG_CDC_DATA,
        "DEADBEEF0001",
        "3-3:1.0",
        interface="SensorArray DATA CTRL",
    )

    monkeypatch.setattr(
        "sensorarray_app.transport.serial_transport.list_ports",
        types.SimpleNamespace(comports=lambda: [cdc1, cdc0, bulk]),
    )
    listed = SerialTransport.list_ports()
    by_dev = {item["device"]: item for item in listed}
    assert by_dev["/dev/ttyACM0"]["usbRole"] == "formal_data_ctrl"
    assert by_dev["/dev/ttyACM0"]["supported"] is True
    assert by_dev["/dev/ttyACM1"]["usbRole"] == "debug_log"
    assert by_dev["/dev/ttyACM1"]["supported"] is False
    assert by_dev["/dev/ttyUSB9"]["usbRole"] == "unsupported_backend_debug"
    assert by_dev["/dev/ttyUSB9"]["supported"] is False

    # Vanished COM8 must not attempt open & must not fall back to another board's VID:PID!
    q: queue.Queue = queue.Queue()
    tr = SerialTransport(q, session_generation=1, port="COM8", owner_token="s1")
    tr._identity = SerialDeviceIdentity(
        device="COM8",
        vid=_VID_ESPRESSIF,
        pid=_PID_OTG_CDC_DATA,
        serialNumber="80B54ECDD9AC",
        location="3-2:1.0",
        usbRole="formal_data_ctrl",
        selectable=True,
    )
    monkeypatch.setattr(
        "sensorarray_app.transport.serial_transport.list_ports",
        types.SimpleNamespace(comports=lambda: [other_board]),
    )
    open_calls: list[str] = []
    monkeypatch.setattr(tr, "_open_handle_without_reset", lambda: open_calls.append(tr.port))
    res = tr._resolve_reconnect_target()
    assert res.status in {"NOT_PRESENT", "IDENTITY_MISMATCH"}
    assert res.port is None
    assert open_calls == []


def test_otg_cdc_skips_usbstream_preference_apply() -> None:
    runtime = BackendRuntime(AppConfiguration())
    runtime.commands.begin_connection(1)
    runtime.preferredUsbStream = "FULL"
    runtime.deviceInfo["usbStream"] = {"mode": "FULL", "scope": "otg_data", "proto": "usb_cdc_data_v1"}
    sent: list[str] = []
    runtime.transport.send_command = sent.append  # type: ignore[method-assign]
    runtime._on_bootstrap_complete(types.SimpleNamespace(sessionGeneration=runtime.commands.sessionGeneration))
    assert not any(cmd.startswith("USBSTREAM=") for cmd in sent)


def test_ble_fragmenter_bounds_and_wifi_ip_filter(monkeypatch) -> None:
    reasm = BleFragmentReassembler()
    body = b"hello-v2-frame"
    crc = crc32_reflected(body)
    frag = f"G,data,1,0,1,{len(body)},{len(body)},{crc:08X}\n".encode("ascii") + body
    out = reasm.feed("data", frag, 1_000, owner_token="ble-1", connection_generation=1)
    assert out == [("data", body)]

    # Conflicting length on same ID drops cleanly
    bad = b"G,data,2,0,2,3,10,00000000\nabcG,data,2,1,2,3,99,00000000\ndef"
    reasm.feed("data", bad, 2_000, owner_token="ble-1", connection_generation=1)
    assert reasm.stats.lengthFailure >= 1

    # Wi-Fi UDP rejects packets from unexpected source IP and reuses control socket
    q: queue.Queue = queue.Queue()
    wifi = WifiUdpTransport(q, session_generation=1, host="192.168.4.1", owner_token="w1")
    fake_sock = types.SimpleNamespace(sent=[])

    def _fake_sendto(payload, addr):
        fake_sock.sent.append((payload, addr))
        return len(payload)

    fake_sock.sendto = _fake_sendto
    wifi._ctrl_socket = fake_sock  # type: ignore[assignment]
    wifi.connectionGeneration = 1
    wifi.write(b"STATE?\n")
    assert fake_sock.sent == [(b"STATE?\n", ("192.168.4.1", WIFI_CTRL_PORT))]

    class _MockSock:
        def __init__(self, packets):
            self._packets = list(packets)
        def recvfrom(self, _n):
            if self._packets:
                return self._packets.pop(0)
            wifi._stop.set()
            raise socket.timeout()
    wifi._rx_sockets["data"] = _MockSock([(b"spoof", ("10.0.0.99", WIFI_DATA_PORT)), (b"real", ("192.168.4.1", WIFI_DATA_PORT))])  # type: ignore[assignment]
    wifi._listen("data", wifi._rx_sockets["data"])
    assert wifi.unexpectedSenderDrops == 1
    env = q.get_nowait()
    assert isinstance(env, TransportEnvelope) and env.rawPayload == b"real"
