from __future__ import annotations

import queue
import threading
import uuid
from dataclasses import asdict
from pathlib import Path

from sensorarray_app.constants import DEFAULT_SERIAL_BAUD
from sensorarray_app.domain.models import TransportEnvelope, TransportStateEvent
from sensorarray_app.transport.base import TransportNotSent
from sensorarray_app.transport.ble_transport import BleTransport
from sensorarray_app.transport.replay_transport import ReplayTransport
from sensorarray_app.transport.serial_transport import SerialTransport
from sensorarray_app.transport.session import SessionManager
from sensorarray_app.transport.wifi_udp_transport import WifiUdpTransport


class TransportManager:
    def __init__(self, output_queue: "queue.Queue[TransportEnvelope | TransportStateEvent]"):
        self.outputQueue = output_queue
        self.sessions = SessionManager()
        self._lock = threading.RLock()
        self.current = None
        self.status: dict = {
            "transport": "none",
            "state": "DISCONNECTED",
            "device": "",
            "sessionGeneration": 0,
            "connectionGeneration": 0,
            "ownerToken": "",
            "reconnectAttempt": 0,
            "reconnectBackoff": 0.0,
            "deviceIdentity": None,
            "error": "",
        }

    def disconnect(self) -> None:
        with self._lock:
            current = self.current
            self.current = None
            generation = self.sessions.next_generation()
            # Invalidate ownerToken/session BEFORE stopping the old worker so any
            # trailing events it emits during shutdown are rejected at arrival.
            self.status.update(
                {
                    "transport": "none",
                    "state": "DISCONNECTED",
                    "device": "",
                    "sessionGeneration": generation,
                    "connectionGeneration": 0,
                    "ownerToken": "",
                    "deviceIdentity": None,
                    "queueCounters": {},
                    "priorityBacklog": 0,
                    "notificationCounts": {},
                    "notificationBytes": {},
                    "hostRawQueueOverflow": 0,
                    "message": "",
                    "error": "",
                }
            )
        if current is not None:
            current.stop()

    def connect_serial(self, port: str, baud: int = DEFAULT_SERIAL_BAUD, auto_reconnect: bool = True) -> int:
        if not str(port or "").strip():
            raise ValueError("serial port is required")
        self.disconnect()
        with self._lock:
            generation = self.sessions.generation
            owner_token = _new_owner_token("serial", generation)
            worker = SerialTransport(
                self.outputQueue,
                generation,
                port,
                baud,
                auto_reconnect=auto_reconnect,
                owner_token=owner_token,
            )
            self.current = worker
            self.status.update(
                {
                    "transport": "serial",
                    "state": "CONNECTING",
                    "device": port,
                    "sessionGeneration": generation,
                    "connectionGeneration": 0,
                    "ownerToken": owner_token,
                    "message": "",
                    "error": "",
                }
            )
        worker.start()
        return generation

    def connect_replay(self, path: str | Path, speed: float = 1.0) -> int:
        self.disconnect()
        with self._lock:
            generation = self.sessions.generation
            owner_token = _new_owner_token("replay", generation)
            worker = ReplayTransport(self.outputQueue, generation, path, speed=speed)
            self.current = worker
            self.status.update(
                {
                    "transport": "replay",
                    "state": "STREAMING",
                    "device": str(path),
                    "sessionGeneration": generation,
                    "connectionGeneration": 0,
                    "ownerToken": owner_token,
                    "message": "",
                    "error": "",
                }
            )
        worker.start()
        return generation

    def connect_ble(
        self,
        address: str,
        device_id: str = "",
        *,
        ble_device=None,
        auto_reconnect: bool = True,
    ) -> int:
        self.disconnect()
        with self._lock:
            generation = self.sessions.generation
            owner_token = _new_owner_token("ble", generation)
            worker = BleTransport(
                self.outputQueue,
                generation,
                address,
                device_id=device_id,
                ble_device=ble_device,
                auto_reconnect=auto_reconnect,
                owner_token=owner_token,
            )
            self.current = worker
            self.status.update(
                {
                    "transport": "ble",
                    "state": "CONNECTING",
                    "device": address,
                    "sessionGeneration": generation,
                    "connectionGeneration": 0,
                    "ownerToken": owner_token,
                    "deviceIdentity": {
                        "transport": "ble",
                        "address": str(address),
                        "deviceId": str(device_id),
                    },
                    "message": "",
                    "error": "",
                }
            )
        worker.start()
        return generation

    def connect_wifi(self, host: str) -> int:
        self.disconnect()
        with self._lock:
            generation = self.sessions.generation
            owner_token = _new_owner_token("wifi", generation)
            worker = WifiUdpTransport(self.outputQueue, generation, host, owner_token=owner_token)
            self.current = worker
            self.status.update(
                {
                    "transport": "wifi",
                    "state": "CONNECTING",
                    "device": host,
                    "sessionGeneration": generation,
                    "connectionGeneration": 0,
                    "ownerToken": owner_token,
                    "message": "",
                    "error": "",
                }
            )
        try:
            worker.start()
        except Exception:
            with self._lock:
                self.current = None
                self.status.update({"state": "ERROR", "ownerToken": ""})
            raise
        return generation

    def send_command(self, command: str) -> None:
        with self._lock:
            current = self.current
            transport_name = str(self.status.get("transport", "none"))
        if current is None or transport_name == "none":
            raise TransportNotSent("no transport connected; command was not sent")
        if transport_name == "replay" or isinstance(current, ReplayTransport):
            raise TransportNotSent("replay transport cannot send command")
        current.send_command(command)

    def request_expected_restart_reconnect(self) -> bool:
        with self._lock:
            current = self.current
        if not isinstance(current, SerialTransport):
            return False
        current.request_reconnect("firmware acknowledged expected RESTART")
        return True

    def write(self, data: bytes) -> dict[str, int | str | bool]:
        with self._lock:
            current = self.current
            transport = str(self.status.get("transport") or getattr(current, "source", "unknown"))
        if current is None or transport in {"none", ""}:
            raise RuntimeError("not connected")
        if isinstance(current, ReplayTransport) or transport == "replay":
            raise TransportNotSent("replay transport does not support write")
        if not hasattr(current, "write"):
            raise NotImplementedError(f"{transport} transport does not support write")
        bytes_written = int(current.write(bytes(data)))
        return {"ok": True, "transport": transport, "bytesWritten": bytes_written}

    def apply_state_event(self, event: TransportStateEvent) -> None:
        with self._lock:
            if event.sessionGeneration != self.status.get("sessionGeneration"):
                return
            current_owner = str(self.status.get("ownerToken") or "")
            if current_owner and event.ownerToken and event.ownerToken != current_owner:
                return
            normalizedState = str(event.state).upper()
            errorMessage = (
                event.message
                if normalizedState in {"ERROR", "FAILED", "UNSUPPORTED_BACKEND"}
                else ""
            )
            self.status.update(
                {
                    "transport": event.source,
                    "state": event.state,
                    "message": event.message,
                    "error": errorMessage,
                    "connectionGeneration": int(event.metadata.get("connectionGeneration", 0) or 0),
                    "reconnectAttempt": int(event.metadata.get("reconnectAttempt", 0) or 0),
                    "reconnectBackoff": float(event.metadata.get("reconnectBackoff", 0.0) or 0.0),
                    "deviceIdentity": event.metadata.get("identity") or self.status.get("deviceIdentity"),
                    "queueCounters": event.metadata.get("queueCounters", self.status.get("queueCounters", {})),
                    "priorityBacklog": int(event.metadata.get("priorityBacklog", self.status.get("priorityBacklog", 0)) or 0),
                    "notificationCounts": event.metadata.get("notificationCounts", self.status.get("notificationCounts", {})),
                    "notificationBytes": event.metadata.get("notificationBytes", self.status.get("notificationBytes", {})),
                    "hostRawQueueOverflow": int(event.metadata.get("hostRawQueueOverflow", self.status.get("hostRawQueueOverflow", 0)) or 0),
                }
            )

    def diagnostics(self) -> dict:
        with self._lock:
            current = self.current
            source_name = str(self.status.get("transport", "none"))
        if isinstance(current, BleTransport):
            fragment_stats = getattr(getattr(current, "_fragmenter", None), "stats", None)
            return {
                "source": "ble",
                "queueCounters": dict(current.queueCounters),
                "priorityBacklog": current.priorityBacklog,
                "notificationCounts": dict(current._notify_counts),
                "notificationBytes": dict(current._notify_bytes),
                "fragment": asdict(fragment_stats) if fragment_stats is not None else {},
            }
        if isinstance(current, SerialTransport):
            return {
                "source": "serial",
                "rawQueueOverflow": int(current.rawQueueOverflow),
                "lifecycleDrops": int(current.lifecycleDrops),
                "bytesReceived": int(current.bytesReceived),
                "packetsReceived": int(current.packetsReceived),
            }
        return {"source": source_name}


def _new_owner_token(source: str, generation: int) -> str:
    return f"{source}:{int(generation)}:{uuid.uuid4().hex[:12]}"
