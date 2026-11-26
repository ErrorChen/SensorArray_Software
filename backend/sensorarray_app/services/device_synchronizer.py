from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from typing import Any, Callable

from sensorarray_app.domain.config_identity import ConfigurationSnapshotEvent
from sensorarray_app.domain.models import (
    BootInfo,
    BuildInfo,
    CalibrationInfo,
    CommandTransactionEvent,
    FdcIsolationInfo,
    LogRecord,
    ProtocolInfo,
    ReadyInfo,
    UsbStreamInfo,
)
from sensorarray_app.transport.base import TransportWriteOutcomeUnknown


@dataclass
class BootstrapStatus:
    state: str = "IDLE"
    phase: str = ""
    source: str = "none"
    sessionGeneration: int = 0
    connectionGeneration: int = 0
    ownerToken: str = ""
    readyPolls: int = 0
    error: str = ""
    commandsSent: list[str] = field(default_factory=list)
    startedMonotonic: float = 0.0
    completedMonotonic: float | None = None
    controlReady: bool = False
    resyncState: str = "idle"
    resyncCount: int = 0
    lastResyncReason: str = ""


class DeviceSynchronizer:
    """Event-driven v2/v1 bootstrap and bounded CONFIG? resynchroniser."""

    _RESPONSE_TAGS = {
        "STATE?": {"MODE"},
        "ROWS?": {"ROWS"},
        "ROWMODES?": {"ROWMODES"},
        "BAT?": {"ABAT", "BATD", "BATERR"},
        "RAIL?": {"ARL", "RAIL"},
        "ST=AUTO": {"ACK"},
        "BTX?": {"ACK"},
    }

    def __init__(
        self,
        sender: Callable[[str], None],
        *,
        ready_poll_interval: float = 0.5,
        maximum_ready_polls: int = 120,
        query_timeout: float = 2.0,
        maximum_query_retries: int = 2,
        maximum_not_published_retries: int = 6,
        maximum_resync_attempts: int = 5,
        on_complete: Callable[[BootstrapStatus], None] | None = None,
        on_authority_installed: Callable[[BootstrapStatus], None] | None = None,
    ):
        self.sender = sender
        self.readyPollInterval = max(0.05, float(ready_poll_interval))
        self.maximumReadyPolls = max(1, int(maximum_ready_polls))
        self.queryTimeout = max(0.2, float(query_timeout))
        self.maximumQueryRetries = max(0, int(maximum_query_retries))
        self.maximumNotPublishedRetries = max(1, int(maximum_not_published_retries))
        self.maximumResyncAttempts = max(1, int(maximum_resync_attempts))
        self.onComplete = on_complete
        self.onAuthorityInstalled = on_authority_installed
        self.status = BootstrapStatus()
        self.protocol: ProtocolInfo | None = None
        self.build: BuildInfo | None = None
        self.boot: BootInfo | None = None
        self.ready: ReadyInfo | None = None
        self.configSnapshot: ConfigurationSnapshotEvent | None = None
        self.calibration: CalibrationInfo | None = None
        self.fdcIsolation: FdcIsolationInfo | None = None
        self.usbStream: UsbStreamInfo | None = None
        self._outstanding = ""
        self._nextReadyPoll = 0.0
        self._nextRetryAt = 0.0
        self._queryDeadline = 0.0
        self._queryRetries = 0
        self._notPublishedRetries = 0
        self._resyncMode = False
        self._resyncAttempts = 0
        self._resyncPending = False

    def start(
        self,
        source: str,
        session_generation: int,
        connection_generation: int,
        *,
        owner_token: str = "",
    ) -> None:
        self.status = BootstrapStatus(
            state="BOOTSTRAPPING",
            phase="PROTO",
            source=str(source),
            sessionGeneration=int(session_generation),
            connectionGeneration=int(connection_generation),
            ownerToken=str(owner_token),
            startedMonotonic=time.monotonic(),
        )
        self.protocol = None
        self.build = None
        self.boot = None
        self.ready = None
        self.configSnapshot = None
        self.calibration = None
        self.fdcIsolation = None
        self.usbStream = None
        self._outstanding = ""
        self._nextReadyPoll = 0.0
        self._nextRetryAt = 0.0
        self._queryDeadline = 0.0
        self._queryRetries = 0
        self._notPublishedRetries = 0
        self._resyncMode = False
        self._resyncAttempts = 0
        self._resyncPending = False
        self._send("PROTO?")

    def stop(self) -> None:
        self._outstanding = ""
        self._resyncPending = False
        if self.status.state == "BOOTSTRAPPING":
            self.status.state = "INTERRUPTED"

    def request_resync(self, reason: str) -> bool:
        """Request bounded metadata/authority resync without replaying setters."""

        if self.status.state in {"IDLE", "INTERRUPTED", "INCOMPATIBLE_FIRMWARE"}:
            return False
        if self.status.source not in {"serial", "ble", "wifi"}:
            return False
        self.status.lastResyncReason = str(reason)
        if self.status.state == "BOOTSTRAPPING":
            # Already bootstrapping; once initial bootstrap reaches SYNCED/COMPLETE, ignore redundant trigger.
            return False
        if self._resyncMode or self._resyncPending:
            # Coalesce overlapping resync requests into the single active cycle.
            return False
        self.status.resyncCount += 1
        self._resyncMode = True
        self._resyncAttempts = 0
        self._notPublishedRetries = 0
        self.status.resyncState = "resyncing"
        if self.protocol is not None and self.protocol.supportsConfigQuery:
            self.status.phase = "RESYNC_CONFIG"
            self._send("CONFIG?")
        else:
            self.status.phase = "RESYNC_STATE"
            self._send("STATE?")
        return True

    def handle(self, event: Any) -> None:
        if not self._matches_epoch(event):
            return
        if not self._resyncMode and self.status.state != "BOOTSTRAPPING":
            return

        if self._resyncMode:
            self._handle_resync_event(event)
            return

        if isinstance(event, ProtocolInfo) and self._outstanding == "PROTO?":
            self.protocol = event
            if not event.compatible:
                self._fail(f"INCOMPATIBLE_FIRMWARE: {event.incompatibility}", state="INCOMPATIBLE_FIRMWARE")
                return
            self._send("BUILD?")
            return
        if isinstance(event, BuildInfo) and self._outstanding == "BUILD?":
            self.build = event
            self._send("BOOT?")
            return
        if isinstance(event, BootInfo) and self._outstanding == "BOOT?":
            self.boot = event
            self._send("READY?")
            return
        if isinstance(event, ReadyInfo) and self._outstanding == "READY?":
            self.ready = event
            if event.ready:
                if self.protocol is not None and self.protocol.supportsConfigQuery:
                    self._notPublishedRetries = 0
                    self._send("CONFIG?")
                else:
                    self._send("STATE?")
            else:
                self.status.phase = "WAITING_READY"
                self.status.readyPolls += 1
                self._outstanding = ""
                self._nextReadyPoll = time.monotonic() + self.readyPollInterval
            return
        if isinstance(event, ConfigurationSnapshotEvent) and self._outstanding == "CONFIG?":
            if not event.identity.known:
                self._schedule_config_retry("CONFIG reported rev=0 / unpublished identity")
                return
            self.configSnapshot = event
            self._mark_authority_ready()
            self._send("FDCISO?")
            return
        if isinstance(event, CommandTransactionEvent) and self._outstanding == "CONFIG?":
            if (
                str(event.commandType).lower() == "config"
                and str(event.phase).lower() == "rejected"
                and str(event.error or "").lower() == "not_published"
            ):
                self._schedule_config_retry("CONFIG not yet published by firmware")
                return
        if isinstance(event, CalibrationInfo) and self._outstanding == "CAL?":
            self.calibration = event
            if self.status.source in {"serial", "ble", "wifi"}:
                self._send("ST=AUTO")
            else:
                self._complete()
            return
        if isinstance(event, FdcIsolationInfo) and self._outstanding == "FDCISO?":
            self.fdcIsolation = event
            self._send("BAT?")
            return
        if isinstance(event, UsbStreamInfo) and self._outstanding == "USBSTREAM?":
            self.usbStream = event
            self._complete()
            return
        if isinstance(event, LogRecord):
            self._handle_log(event)

    def _handle_resync_event(self, event: Any) -> None:
        if isinstance(event, ConfigurationSnapshotEvent) and self._outstanding == "CONFIG?":
            if not event.identity.known:
                self._schedule_resync_retry("CONFIG reported rev=0 during resync")
                return
            self.configSnapshot = event
            self._finish_resync()
            return
        if isinstance(event, CommandTransactionEvent) and self._outstanding == "CONFIG?":
            if (
                str(event.commandType).lower() == "config"
                and str(event.phase).lower() == "rejected"
                and str(event.error or "").lower() == "not_published"
            ):
                self._schedule_resync_retry("CONFIG not published during resync")
                return
        if isinstance(event, LogRecord) and self._outstanding in {"STATE?", "ROWS?", "ROWMODES?"}:
            tags = self._RESPONSE_TAGS.get(self._outstanding, set())
            if event.tag not in tags:
                return
            if self._outstanding == "STATE?":
                self._send("ROWS?")
            elif self._outstanding == "ROWS?":
                self._send("ROWMODES?")
            elif self._outstanding == "ROWMODES?":
                self._finish_resync()

    def tick(self, now: float | None = None) -> None:
        current = time.monotonic() if now is None else float(now)
        if self._resyncMode:
            if not self._outstanding and self._nextRetryAt > 0.0 and current >= self._nextRetryAt:
                self._nextRetryAt = 0.0
                cmd = "CONFIG?" if (self.protocol is not None and self.protocol.supportsConfigQuery) else "STATE?"
                self._send(cmd)
                return
            if self._outstanding and current >= self._queryDeadline:
                self._schedule_resync_retry(f"resync {self._outstanding} timed out")
            return

        if self.status.state != "BOOTSTRAPPING":
            return
        if not self._outstanding and self._nextRetryAt > 0.0 and current >= self._nextRetryAt:
            self._nextRetryAt = 0.0
            self._send("CONFIG?")
            return
        if self._outstanding and current >= self._queryDeadline:
            command = self._outstanding
            if self._queryRetries >= self.maximumQueryRetries:
                self._fail(f"bootstrap {command} timed out after bounded retries")
                return
            self._queryRetries += 1
            self._outstanding = ""
            self._send(command, retry=True)
            return
        if self.status.phase != "WAITING_READY":
            return
        if current < self._nextReadyPoll:
            return
        if self.status.readyPolls >= self.maximumReadyPolls:
            self._fail("READY remained false after bounded polling")
            return
        self._send("READY?")

    def snapshot(self) -> dict[str, Any]:
        return {
            **asdict(self.status),
            "protocol": asdict(self.protocol) if self.protocol else None,
            "build": asdict(self.build) if self.build else None,
            "boot": asdict(self.boot) if self.boot else None,
            "ready": asdict(self.ready) if self.ready else None,
            "calibration": asdict(self.calibration) if self.calibration else None,
            "fdcIsolation": asdict(self.fdcIsolation) if self.fdcIsolation else None,
            "usbStream": asdict(self.usbStream) if self.usbStream else None,
        }

    def _matches_epoch(self, event: Any) -> bool:
        event_session = getattr(event, "sessionGeneration", None)
        if event_session is not None and int(event_session) != self.status.sessionGeneration:
            return False
        event_owner = getattr(event, "ownerToken", "")
        if self.status.ownerToken and event_owner and event_owner != self.status.ownerToken:
            return False
        event_conn = getattr(event, "connectionGeneration", 0)
        if self.status.connectionGeneration and event_conn and int(event_conn) != self.status.connectionGeneration:
            return False
        return True

    def _handle_log(self, record: LogRecord) -> None:
        tags = self._RESPONSE_TAGS.get(self._outstanding)
        if not tags or record.tag not in tags:
            return
        if self._outstanding == "BTX?" and record.parsedFields.get("cmd", "").upper() != "BTX":
            return
        if self._outstanding == "ROWMODES?":
            self._mark_authority_ready()
        if self._outstanding == "ST=AUTO":
            if (
                record.parsedFields.get("cmd", "").upper() != "ST"
                or record.parsedFields.get("v", "").lower() != "auto"
            ):
                return
            if self.status.source == "serial":
                self._send("USBSTREAM?")
            elif self.status.source == "ble":
                self._send("BTX?")
            else:
                self._complete()
            return
        next_query = {
            "STATE?": "ROWS?",
            "ROWS?": "ROWMODES?",
            "ROWMODES?": "FDCISO?",
            "BAT?": "RAIL?",
            "RAIL?": "CAL?",
        }.get(self._outstanding)
        if next_query:
            self._send(next_query)
        elif self._outstanding == "BTX?":
            self._complete()

    def _schedule_config_retry(self, reason: str) -> None:
        self._notPublishedRetries += 1
        if self._notPublishedRetries > self.maximumNotPublishedRetries:
            self._fail(f"CONFIG remained unavailable: {reason}")
            return
        self._outstanding = ""
        self._queryDeadline = 0.0
        self.status.phase = "WAITING_CONFIG_PUBLISH"
        self._nextRetryAt = time.monotonic() + 0.25

    def _schedule_resync_retry(self, reason: str) -> None:
        self._resyncAttempts += 1
        if self._resyncAttempts >= self.maximumResyncAttempts:
            self._resyncMode = False
            self._outstanding = ""
            self._nextRetryAt = 0.0
            self._queryDeadline = 0.0
            self.status.resyncState = "unresolved"
            self.status.state = "UNRESOLVED"
            self.status.phase = "UNRESOLVED"
            self.status.error = f"Resync budget exhausted: {reason}"
            return
        self._outstanding = ""
        self._queryDeadline = 0.0
        delay = min(2.0, 0.25 * (2 ** (self._resyncAttempts - 1)))
        self._nextRetryAt = time.monotonic() + delay

    def _finish_resync(self) -> None:
        self._resyncMode = False
        self._outstanding = ""
        self._nextRetryAt = 0.0
        self._queryDeadline = 0.0
        self.status.resyncState = "synced"
        self.status.state = "SYNCED"
        self.status.phase = "COMPLETE"
        self.status.controlReady = True
        self.status.error = ""

    def _mark_authority_ready(self) -> None:
        self.status.controlReady = True
        if self.onAuthorityInstalled is not None:
            self.onAuthorityInstalled(self.status)

    def _send(self, command: str, *, retry: bool = False) -> None:
        if not retry:
            self._queryRetries = 0
        try:
            self.sender(command)
        except TransportWriteOutcomeUnknown:
            self._outstanding = command
            self.status.phase = f"{command.removesuffix('?')}_OUTCOME_UNKNOWN"
            self._queryDeadline = time.monotonic() + self.queryTimeout
            self.status.commandsSent.append(command)
            return
        except Exception as exc:
            if self._resyncMode:
                self._schedule_resync_retry(str(exc))
            else:
                self._fail(f"bootstrap {command} failed: {exc}")
            return
        self._outstanding = command
        if not self._resyncMode:
            self.status.phase = command.removesuffix("?")
        self._queryDeadline = time.monotonic() + self.queryTimeout
        self.status.commandsSent.append(command)

    def _complete(self) -> None:
        self._outstanding = ""
        self._queryDeadline = 0.0
        self.status.state = "SYNCED"
        self.status.phase = "COMPLETE"
        self.status.controlReady = True
        self.status.resyncState = "synced"
        self.status.completedMonotonic = time.monotonic()
        if self.onComplete is not None:
            self.onComplete(self.status)

    def _fail(self, message: str, *, state: str = "FAILED") -> None:
        self._outstanding = ""
        self._nextRetryAt = 0.0
        self._queryDeadline = 0.0
        self.status.state = state
        self.status.error = str(message)
        self.status.completedMonotonic = time.monotonic()


__all__ = ["BootstrapStatus", "DeviceSynchronizer"]
