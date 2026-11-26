from __future__ import annotations

import os
import queue
import threading
import time
from dataclasses import asdict, dataclass
from typing import Any

from sensorarray_app.constants import DEFAULT_SERIAL_BAUD
from sensorarray_app.domain.models import TransportEnvelope, TransportStateEvent
from sensorarray_app.transport.base import TransportNotSent, TransportShutdownTimeout, TransportWriteOutcomeUnknown

try:
    import serial
    from serial.tools import list_ports
except Exception:  # pragma: no cover
    serial = None
    list_ports = None

_VID_ESPRESSIF = 0x303A
_PID_OTG_CDC_DATA = 0x4042
_PID_OTG_VENDOR_BULK = 0x4041
_PID_USJ_LEGACY = 0x1001


@dataclass(frozen=True)
class SerialDeviceIdentity:
    device: str
    name: str = ""
    description: str = ""
    hwid: str = ""
    vid: int | None = None
    pid: int | None = None
    serialNumber: str = ""
    location: str = ""
    manufacturer: str = ""
    product: str = ""
    interface: str = ""
    usbRole: str = "legacy_serial"
    usbBackend: str = ""
    selectable: bool = True
    unsupportedReason: str = ""


@dataclass(frozen=True)
class SerialReconnectResolution:
    status: str  # UNIQUE_CANDIDATE | NOT_PRESENT | AMBIGUOUS | IDENTITY_MISMATCH | ENUMERATION_ERROR | UNSUPPORTED_BACKEND
    port: str | None = None
    candidates: tuple[str, ...] = ()
    reason: str = ""


class SerialTransport:
    source = "serial"

    def __init__(
        self,
        output_queue: "queue.Queue[TransportEnvelope | TransportStateEvent]",
        session_generation: int,
        port: str,
        baud: int = DEFAULT_SERIAL_BAUD,
        read_size: int = 4096,
        auto_reconnect: bool = True,
        owner_token: str = "",
    ):
        self.outputQueue = output_queue
        self.sessionGeneration = int(session_generation)
        self.ownerToken = str(owner_token)
        if not str(port or "").strip():
            raise ValueError("serial port is required")
        self.port = str(port).strip()
        self.baud = int(baud or DEFAULT_SERIAL_BAUD)
        self.readSize = max(256, int(read_size))
        self.autoReconnect = bool(auto_reconnect)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._handle: Any | None = None
        self._handle_lock = threading.Lock()
        self._reconnect_requested = threading.Event()
        self._reconnect_reason = "expected device restart"
        self.bytesReceived = 0
        self.packetsReceived = 0
        self.lastError = ""
        self.connectionGeneration = 0
        self.reconnectAttempt = 0
        self.reconnectBackoff = 0.0
        self.rawQueueOverflow = 0
        self.lifecycleDrops = 0
        self._overflow_pending = False
        self._identity = self._identity_for_device(self.port)

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            raise RuntimeError("serial transport is already running")
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="SensorArraySerialTransport", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._close()
        if self._thread is not None:
            self._thread.join(timeout=5.0)
            if self._thread.is_alive():
                raise TransportShutdownTimeout("serial worker did not stop within 5 seconds")
        self._thread = None

    def send_command(self, command: str) -> None:
        self.write((command.rstrip() + "\n").encode("ascii", errors="strict"))

    def request_reconnect(self, reason: str = "expected device restart") -> None:
        self._reconnect_reason = str(reason or "expected device restart")
        self._reconnect_requested.set()

    def write(self, data: bytes) -> int:
        payload = bytes(data)
        with self._handle_lock:
            handle = self._handle
            if handle is None:
                raise TransportNotSent("serial is not connected; command was not sent")
            try:
                written = handle.write(payload)
            except Exception as exc:
                raise TransportWriteOutcomeUnknown("serial write failed after submission; firmware outcome is unknown") from exc
        count = int(written if written is not None else len(payload))
        if count != len(payload):
            raise TransportWriteOutcomeUnknown(f"serial accepted {count}/{len(payload)} bytes; firmware outcome is unknown")
        return count

    @staticmethod
    def list_ports() -> list[dict[str, Any]]:
        if list_ports is None:
            raise RuntimeError("pyserial is not installed or serial.tools.list_ports is unavailable")
        identities = [_identity_from_port(item) for item in list_ports.comports()]
        priority_map = {
            "formal_data_ctrl": 0,
            "legacy_serial": 1,
            "debug_log": 2,
            "unsupported_backend_debug": 3,
        }
        identities.sort(key=lambda item: (priority_map.get(item.usbRole, 9), item.device))
        ports: list[dict[str, Any]] = []
        for identity in identities:
            payload = asdict(identity)
            role_suffix = (
                " [DATA+CTRL]"
                if identity.usbRole == "formal_data_ctrl"
                else " [Debug Log Only]"
                if identity.usbRole == "debug_log"
                else " [Unsupported Vendor Bulk Debug]"
                if identity.usbRole == "unsupported_backend_debug"
                else ""
            )
            payload.update(
                {
                    "supported": bool(identity.selectable),
                    "serial_number": identity.serialNumber,
                    "label": (
                        f"{identity.device} - {identity.description}{role_suffix}"
                        if identity.description
                        else f"{identity.device}{role_suffix}"
                    ),
                    "value": identity.device,
                }
            )
            ports.append(payload)
        return ports

    def _run(self) -> None:
        if self._identity is not None and self._identity.usbRole == "unsupported_backend_debug":
            self.lastError = self._identity.unsupportedReason
            self._put_state("UNSUPPORTED_BACKEND", self._identity.unsupportedReason)
            self._put_state("DISCONNECTED", "")
            return

        self._put_state("CONNECTING", f"opening {self.port} at {self.baud}")
        allow_open = True
        while not self._stop.is_set():
            if not allow_open:
                resolution = self._resolve_reconnect_target()
                if resolution.status != "UNIQUE_CANDIDATE" or resolution.port is None:
                    self.reconnectAttempt += 1
                    self.reconnectBackoff = min(5.0, max(0.5, float(self.reconnectAttempt)))
                    if resolution.status == "AMBIGUOUS":
                        self._put_state("RECONNECT_AMBIGUOUS", resolution.reason)
                    elif resolution.status == "UNSUPPORTED_BACKEND":
                        self._put_state("UNSUPPORTED_BACKEND", resolution.reason)
                    else:
                        self._put_state("RECONNECT_WAIT", resolution.reason or f"waiting for {self.port}")
                    self._stop.wait(self.reconnectBackoff)
                    continue
                if resolution.port != self.port:
                    old_port = self.port
                    self.port = resolution.port
                    self._identity = self._identity_for_device(self.port) or self._identity
                    self._put_state("REENUMERATED", f"{old_port} -> {self.port}")
                allow_open = True

            try:
                if serial is None:
                    raise RuntimeError("pyserial is not installed")
                handle = self._open_handle_without_reset()
                with self._handle_lock:
                    self._handle = handle
                self.connectionGeneration += 1
                self.reconnectAttempt = 0
                self.reconnectBackoff = 0.0
                self._put_state("CONNECTED", f"connected {self.port}")
                self._put_state("STREAMING", self.port)
                while not self._stop.is_set():
                    self._raise_if_reconnect_requested()
                    with self._handle_lock:
                        active_handle = self._handle
                    if active_handle is None:
                        break
                    data = active_handle.read(self.readSize)
                    self._raise_if_reconnect_requested()
                    if not data:
                        continue
                    self.bytesReceived += len(data)
                    self.packetsReceived += 1
                    self._put_envelope(data)
            except _ExpectedSerialReconnect as exc:
                if self._stop.is_set():
                    break
                self._close()
                self._put_state("CONNECTION_RESET", "discarding partial serial frame state")
                self.reconnectAttempt += 1
                resolution = self._resolve_reconnect_target()
                self.reconnectBackoff = 0.5
                if resolution.status == "UNIQUE_CANDIDATE" and resolution.port is not None:
                    if resolution.port != self.port:
                        old_port = self.port
                        self.port = resolution.port
                        self._identity = self._identity_for_device(self.port) or self._identity
                        self._put_state("REENUMERATED", f"{old_port} -> {self.port}")
                    self._put_state("RECONNECTING", str(exc))
                    allow_open = True
                else:
                    if resolution.status == "AMBIGUOUS":
                        self._put_state("RECONNECT_AMBIGUOUS", resolution.reason)
                    else:
                        self._put_state("RECONNECT_WAIT", resolution.reason or str(exc))
                    self._put_state("RECONNECTING", str(exc))
                    allow_open = False
                self._stop.wait(self.reconnectBackoff)
            except Exception as exc:
                if self._stop.is_set():
                    break
                self.lastError = str(exc)
                self._put_state("ERROR", str(exc))
                self._close()
                if not self.autoReconnect:
                    break
                self._put_state("CONNECTION_RESET", "discarding partial serial frame state")
                self.reconnectAttempt += 1
                self.reconnectBackoff = min(5.0, max(0.5, float(self.reconnectAttempt)))
                resolution = self._resolve_reconnect_target()
                if resolution.status == "UNIQUE_CANDIDATE" and resolution.port is not None:
                    if resolution.port != self.port:
                        old_port = self.port
                        self.port = resolution.port
                        self._identity = self._identity_for_device(self.port) or self._identity
                        self._put_state("REENUMERATED", f"{old_port} -> {self.port}")
                    self._put_state("RECONNECTING", str(exc))
                    allow_open = True
                else:
                    if resolution.status == "AMBIGUOUS":
                        self._put_state("RECONNECT_AMBIGUOUS", resolution.reason)
                    elif resolution.status == "UNSUPPORTED_BACKEND":
                        self._put_state("UNSUPPORTED_BACKEND", resolution.reason)
                    else:
                        self._put_state("RECONNECT_WAIT", resolution.reason or str(exc))
                    self._put_state("RECONNECTING", str(exc))
                    allow_open = False
                self._stop.wait(self.reconnectBackoff)
        self._close()
        self._put_state("DISCONNECTED", "")

    def _raise_if_reconnect_requested(self) -> None:
        if self._reconnect_requested.is_set():
            self._reconnect_requested.clear()
            raise _ExpectedSerialReconnect(self._reconnect_reason)

    def _open_handle_without_reset(self) -> Any:
        if serial is None:  # pragma: no cover
            raise RuntimeError("pyserial is not installed")
        handle = serial.Serial()
        handle.port = self.port
        handle.baudrate = self.baud
        handle.timeout = 0.05
        handle.write_timeout = 1.0
        handle.dtr = False
        handle.rts = False
        handle.open()
        return handle

    def _put_envelope(self, data: bytes) -> None:
        if self._overflow_pending:
            if not self._put_state("SERIAL_RX_OVERFLOW", f"raw chunks dropped={self.rawQueueOverflow}"):
                return
            self._overflow_pending = False
        envelope = TransportEnvelope(
            source="serial",
            channel="data",
            deviceId=self._stable_device_id(),
            sessionGeneration=self.sessionGeneration,
            receivedMonotonicNs=time.monotonic_ns(),
            receivedWallTime=time.time(),
            rawPayload=bytes(data),
            connectionGeneration=self.connectionGeneration,
            ownerToken=self.ownerToken,
        )
        try:
            self.outputQueue.put(envelope, timeout=0.05)
        except queue.Full:
            self.rawQueueOverflow += 1
            self._overflow_pending = True

    def _put_state(self, state: str, message: str) -> bool:
        event = TransportStateEvent(
            "serial",
            state,
            self.sessionGeneration,
            message,
            {
                "port": self.port,
                "baud": self.baud,
                "connectionGeneration": self.connectionGeneration,
                "reconnectAttempt": self.reconnectAttempt,
                "reconnectBackoff": self.reconnectBackoff,
                "identity": asdict(self._identity) if self._identity else None,
                "hostRawQueueOverflow": self.rawQueueOverflow,
            },
            ownerToken=self.ownerToken,
        )
        try:
            self.outputQueue.put(event, timeout=0.2)
            return True
        except queue.Full:
            self.lifecycleDrops += 1
            return False

    def _identity_for_device(self, device: str) -> SerialDeviceIdentity | None:
        if list_ports is None:
            return None
        try:
            real_target = os.path.realpath(device)
            items = [_identity_from_port(item) for item in list_ports.comports()]
        except Exception:
            return None
        exact = [item for item in items if item.device == device]
        if len(exact) == 1:
            return exact[0]
        resolved = [item for item in items if os.path.realpath(item.device) == real_target]
        return resolved[0] if len(resolved) == 1 else None

    def _resolve_reconnect_port(self) -> str | None:
        resolution = self._resolve_reconnect_target()
        return resolution.port if resolution.status == "UNIQUE_CANDIDATE" else None

    def _resolve_reconnect_target(self) -> SerialReconnectResolution:
        if list_ports is None:
            return SerialReconnectResolution("UNIQUE_CANDIDATE", self.port, (self.port,), "list_ports unavailable")
        try:
            candidates = [_identity_from_port(item) for item in list_ports.comports()]
        except Exception as exc:
            return SerialReconnectResolution("ENUMERATION_ERROR", None, (), f"port enumeration failed: {exc}")

        identity = self._identity
        if identity is None:
            same_path = [candidate for candidate in candidates if candidate.device == self.port]
            if len(same_path) == 1:
                return SerialReconnectResolution("UNIQUE_CANDIDATE", same_path[0].device, (same_path[0].device,), "")
            return SerialReconnectResolution("NOT_PRESENT", None, (), f"serial port {self.port} not found")

        # Only match compatible interface role when the board exposes multiple CDC endpoints (303A:4042).
        formal_candidates = [
            item
            for item in candidates
            if item.usbRole != "debug_log" or identity.usbRole == "debug_log"
        ]

        if identity.serialNumber:
            matches = [
                item
                for item in formal_candidates
                if item.serialNumber == identity.serialNumber
                and (identity.vid is None or item.vid == identity.vid)
                and (identity.pid is None or item.pid == identity.pid)
            ]
            if not matches:
                # Never fall back to bare VID:PID across different serial numbers!
                other_same_vid_pid = [
                    item
                    for item in formal_candidates
                    if identity.vid is not None
                    and item.vid == identity.vid
                    and identity.pid is not None
                    and item.pid == identity.pid
                ]
                unsupported_same_serial = [
                    item
                    for item in candidates
                    if item.serialNumber == identity.serialNumber and item.usbRole == "unsupported_backend_debug"
                ]
                if unsupported_same_serial:
                    return SerialReconnectResolution(
                        "UNSUPPORTED_BACKEND",
                        None,
                        tuple(item.device for item in unsupported_same_serial),
                        unsupported_same_serial[0].unsupportedReason,
                    )
                if other_same_vid_pid:
                    return SerialReconnectResolution(
                        "IDENTITY_MISMATCH",
                        None,
                        tuple(item.device for item in other_same_vid_pid),
                        f"device with serial {identity.serialNumber} absent; another board present",
                    )
                return SerialReconnectResolution(
                    "NOT_PRESENT",
                    None,
                    (),
                    f"serial device {identity.serialNumber} is not attached",
                )
            if len(matches) == 1:
                if matches[0].usbRole == "unsupported_backend_debug":
                    return SerialReconnectResolution(
                        "UNSUPPORTED_BACKEND",
                        None,
                        (matches[0].device,),
                        matches[0].unsupportedReason,
                    )
                return SerialReconnectResolution("UNIQUE_CANDIDATE", matches[0].device, (matches[0].device,), "")
            # Same serial & multiple matching interfaces: narrow by location/interface if possible.
            narrowed = [
                item
                for item in matches
                if (identity.location and item.location == identity.location)
                or (identity.interface and item.interface == identity.interface)
            ]
            if len(narrowed) == 1:
                return SerialReconnectResolution("UNIQUE_CANDIDATE", narrowed[0].device, (narrowed[0].device,), "")
            return SerialReconnectResolution(
                "AMBIGUOUS",
                None,
                tuple(item.device for item in matches),
                "multiple matching serial endpoints found",
            )

        stable_matches = [
            item
            for item in formal_candidates
            if (
                identity.location
                and item.location == identity.location
                and (identity.vid is None or item.vid == identity.vid)
                and (identity.pid is None or item.pid == identity.pid)
            )
            or (
                identity.hwid
                and item.hwid == identity.hwid
                and (identity.vid is None or item.vid == identity.vid)
                and (identity.pid is None or item.pid == identity.pid)
            )
        ]
        if len(stable_matches) == 1:
            return SerialReconnectResolution("UNIQUE_CANDIDATE", stable_matches[0].device, (stable_matches[0].device,), "")
        if len(stable_matches) > 1:
            return SerialReconnectResolution(
                "AMBIGUOUS",
                None,
                tuple(item.device for item in stable_matches),
                "multiple matching ports at hardware location",
            )
        if identity.vid is None or identity.pid is None:
            return SerialReconnectResolution("NOT_PRESENT", None, (), f"port {self.port} absent")
        vid_pid = [item for item in formal_candidates if item.vid == identity.vid and item.pid == identity.pid]
        if len(vid_pid) == 1:
            return SerialReconnectResolution("UNIQUE_CANDIDATE", vid_pid[0].device, (vid_pid[0].device,), "")
        if len(vid_pid) > 1:
            return SerialReconnectResolution(
                "AMBIGUOUS",
                None,
                tuple(item.device for item in vid_pid),
                "multiple USB VID:PID candidates found",
            )
        return SerialReconnectResolution("NOT_PRESENT", None, (), f"port {self.port} absent")

    def _stable_device_id(self) -> str:
        identity = self._identity
        if identity is None:
            return self.port
        if identity.serialNumber:
            return f"serial:{identity.vid or 0:04X}:{identity.pid or 0:04X}:{identity.serialNumber}"
        return f"serial:{identity.location or identity.hwid or identity.device}"

    def _close(self) -> None:
        with self._handle_lock:
            handle = self._handle
            self._handle = None
        if handle is not None:
            try:
                handle.close()
            except Exception:
                pass


def _classify_usb_port(vid: int | None, pid: int | None, interface: str, description: str, location: str) -> tuple[str, str, bool, str]:
    iface_lower = interface.lower()
    desc_lower = description.lower()
    loc_lower = location.lower()
    if vid == _VID_ESPRESSIF and pid == _PID_OTG_CDC_DATA:
        if "debug" in iface_lower or "debug" in desc_lower or loc_lower.endswith(":1.2"):
            return (
                "debug_log",
                "usb_cdc_data_v1",
                False,
                "CDC1 is debug log only; select CDC0 (DATA CTRL) for control and scientific stream.",
            )
        return ("formal_data_ctrl", "usb_cdc_data_v1", True, "")
    if vid == _VID_ESPRESSIF and pid == _PID_OTG_VENDOR_BULK:
        return (
            "unsupported_backend_debug",
            "usb_vendor_bulk_v1",
            False,
            "Vendor Bulk USB backend (303A:4041) exposes only a debug CDC port; switch firmware USB backend to CDC (303A:4042).",
        )
    if vid == _VID_ESPRESSIF and pid == _PID_USJ_LEGACY:
        return ("legacy_serial", "usb_usj_legacy_v1", True, "")
    return ("legacy_serial", "", True, "")


def _identity_from_port(item: Any) -> SerialDeviceIdentity:
    vid = getattr(item, "vid", None)
    pid = getattr(item, "pid", None)
    description = str(getattr(item, "description", "") or "")
    location = str(getattr(item, "location", "") or "")
    interface = str(getattr(item, "interface", "") or "")
    usb_role, usb_backend, selectable, unsupported_reason = _classify_usb_port(vid, pid, interface, description, location)
    return SerialDeviceIdentity(
        device=str(getattr(item, "device", "")),
        name=str(getattr(item, "name", "") or getattr(item, "device", "")),
        description=description,
        hwid=str(getattr(item, "hwid", "") or ""),
        vid=vid,
        pid=pid,
        serialNumber=str(getattr(item, "serial_number", "") or ""),
        location=location,
        manufacturer=str(getattr(item, "manufacturer", "") or ""),
        product=str(getattr(item, "product", "") or ""),
        interface=interface,
        usbRole=usb_role,
        usbBackend=usb_backend,
        selectable=selectable,
        unsupportedReason=unsupported_reason,
    )


class _ExpectedSerialReconnect(RuntimeError):
    """Internal control flow for an expected same-session CDC reacquire."""
