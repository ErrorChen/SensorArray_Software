from __future__ import annotations

import ipaddress
import queue
import socket
import threading
import time

from sensorarray_app.constants import WIFI_CTRL_PORT, WIFI_DATA_PORT, WIFI_LOG_PORT
from sensorarray_app.domain.models import TransportEnvelope, TransportStateEvent
from sensorarray_app.transport.base import (
    TransportNotSent,
    TransportShutdownTimeout,
    TransportWriteOutcomeUnknown,
)


class WifiUdpTransport:
    source = "wifi"

    def __init__(
        self,
        output_queue: "queue.Queue",
        session_generation: int,
        host: str,
        *,
        owner_token: str = "",
    ):
        self.outputQueue = output_queue
        self.sessionGeneration = int(session_generation)
        self.host = str(host).strip()
        self.ownerToken = str(owner_token)
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._rx_sockets: dict[str, socket.socket] = {}
        self._ctrl_socket: socket.socket | None = None
        self._write_lock = threading.Lock()
        self.connectionGeneration = 0
        self.unexpectedSenderDrops = 0
        self._expected_ips = _resolve_host_ips(self.host)

    def start(self) -> None:
        if self._threads:
            raise RuntimeError("Wi-Fi UDP transport is already running")
        self._stop.clear()
        self._expected_ips = _resolve_host_ips(self.host)
        bound: dict[str, socket.socket] = {}
        try:
            for channel, port in (("data", WIFI_DATA_PORT), ("log", WIFI_LOG_PORT), ("ctrl", WIFI_CTRL_PORT)):
                sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                sock.bind(("", port))
                sock.settimeout(0.2)
                bound[channel] = sock
            self._ctrl_socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        except Exception as exc:
            for sock in bound.values():
                try:
                    sock.close()
                except Exception:
                    pass
            if self._ctrl_socket is not None:
                try:
                    self._ctrl_socket.close()
                except Exception:
                    pass
                self._ctrl_socket = None
            self._put_state("ERROR", f"wifi bind failed: {exc}")
            raise

        self._rx_sockets = bound
        self.connectionGeneration += 1
        for channel, sock in self._rx_sockets.items():
            thread = threading.Thread(
                target=self._listen,
                args=(channel, sock),
                name=f"SensorArrayWifi{channel}",
                daemon=True,
            )
            self._threads.append(thread)
            thread.start()
        self._put_state("CONNECTED", self.host)
        self._put_state("STREAMING", self.host)

    def stop(self) -> None:
        self._stop.set()
        with self._write_lock:
            if self._ctrl_socket is not None:
                try:
                    self._ctrl_socket.close()
                except Exception:
                    pass
                self._ctrl_socket = None
        for sock in list(self._rx_sockets.values()):
            try:
                sock.close()
            except Exception:
                pass
        self._rx_sockets.clear()
        for thread in list(self._threads):
            thread.join(timeout=2.0)
            if thread.is_alive():
                raise TransportShutdownTimeout(f"Wi-Fi listener {thread.name} did not stop within timeout")
        self._threads.clear()
        self._put_state("DISCONNECTED", "")

    def send_command(self, command: str) -> None:
        self.write((command.rstrip() + "\n").encode("ascii", errors="strict"))

    def write(self, data: bytes) -> int:
        payload = bytes(data)
        with self._write_lock:
            sock = self._ctrl_socket
            if sock is None or self._stop.is_set():
                raise TransportNotSent("Wi-Fi transport is not connected; command was not sent")
            try:
                written = sock.sendto(payload, (self.host, WIFI_CTRL_PORT))
            except OSError as exc:
                raise TransportWriteOutcomeUnknown(f"Wi-Fi UDP send error: {exc}") from exc
        return int(written)

    def _listen(self, channel: str, sock: socket.socket) -> None:
        try:
            while not self._stop.is_set():
                try:
                    data, address = sock.recvfrom(8192)
                except socket.timeout:
                    continue
                except OSError:
                    if self._stop.is_set():
                        break
                    raise
                sender_ip = address[0] if address else ""
                if self._expected_ips and sender_ip not in self._expected_ips:
                    self.unexpectedSenderDrops += 1
                    continue
                envelope = TransportEnvelope(
                    source="wifi",
                    channel=channel,  # type: ignore[arg-type]
                    deviceId=self.host,
                    sessionGeneration=self.sessionGeneration,
                    receivedMonotonicNs=time.monotonic_ns(),
                    receivedWallTime=time.time(),
                    rawPayload=data,
                    remoteAddress=f"{address[0]}:{address[1]}",
                    connectionGeneration=self.connectionGeneration,
                    ownerToken=self.ownerToken,
                )
                try:
                    self.outputQueue.put_nowait(envelope)
                except queue.Full:
                    pass
        except Exception as exc:
            if not self._stop.is_set():
                self._put_state("ERROR", f"{channel}:{exc}")

    def _put_state(self, state: str, message: str) -> None:
        try:
            self.outputQueue.put_nowait(
                TransportStateEvent(
                    "wifi",
                    state,
                    self.sessionGeneration,
                    message,
                    {
                        "host": self.host,
                        "connectionGeneration": self.connectionGeneration,
                    },
                    ownerToken=self.ownerToken,
                )
            )
        except queue.Full:
            pass


def _resolve_host_ips(host: str) -> set[str]:
    if not host:
        return set()
    try:
        ipaddress.ip_address(host)
        return {host}
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, None, socket.AF_INET, socket.SOCK_DGRAM)
        return {str(info[4][0]) for info in infos if info[4]}
    except OSError:
        return set()
