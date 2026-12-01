from __future__ import annotations

import queue
import threading
import time
from collections import deque
from dataclasses import asdict, replace
from typing import Any

import numpy as np

from sensorarray_app.app.baseline_and_frames import RuntimeBaselineAndFramesMixin
from sensorarray_app.app.configuration import AppConfiguration
from sensorarray_app.app.event_lifecycle_handlers import RuntimeLifecycleEventMixin
from sensorarray_app.app.state import UiState as UiModel
from sensorarray_app.constants import RAW_INPUT_QUEUE_SIZE
from sensorarray_app.domain.baseline import BaselineSession
from sensorarray_app.domain.models import (
    BatteryTelemetry,
    BootInfo,
    CapacitanceFrame,
    CommandAccepted,
    CommandApplied,
    CommandTransactionEvent,
    DisplayMode,
    LogRecord,
    MeasurementFrame,
    MixedMeasurementFrame,
    ParserErrorEvent,
    PerformanceInfo,
    RailTelemetry,
    ResistanceFrame,
    TransportEnvelope,
    TransportStateEvent,
    VoltageFrame,
)
from sensorarray_app.domain.selection import correct_selection, select_group
from sensorarray_app.protocol.registry import ProtocolRegistry
from sensorarray_app.services.command_service import CommandService
from sensorarray_app.services.device_synchronizer import DeviceSynchronizer
from sensorarray_app.services.discovery_service import scan_ble, scan_wifi
from sensorarray_app.services.recording_service import ScientificRecorder
from sensorarray_app.store.matrix_store import MatrixStore
from sensorarray_app.store.raw_log_store import RawLogStore
from sensorarray_app.store.statistics_store import StatisticsStore
from sensorarray_app.store.telemetry_store import TelemetryStore
from sensorarray_app.transport.base import TransportWriteOutcomeUnknown
from sensorarray_app.transport.manager import TransportManager


class SensorArrayRuntime(RuntimeLifecycleEventMixin, RuntimeBaselineAndFramesMixin):
    def __init__(self, config: AppConfiguration):
        self.config = config
        self.inputQueue: queue.Queue[TransportEnvelope | TransportStateEvent] = queue.Queue(maxsize=RAW_INPUT_QUEUE_SIZE)
        self.registry = ProtocolRegistry()
        self.matrixStore = MatrixStore(config.historyFrames)
        self.rawLogs = RawLogStore(config.maxLogLines)
        self.telemetry = TelemetryStore()
        self.stats = StatisticsStore()
        self.transport = TransportManager(self.inputQueue)
        self.commands = CommandService()
        self.synchronizer = DeviceSynchronizer(self.transport.send_command)
        self.recorder = ScientificRecorder()
        self.deviceInfo: dict[str, Any] = {
            "boot": None,
            "ready": None,
            "protocol": None,
            "build": None,
            "performance": {},
            "fdcIsolation": None,
            "usbStream": None,
            "calibration": None,
            "lifecycleEvents": [],
        }
        self._lastConnectionGeneration = 0
        self._lastBootstrapEpoch: tuple[str, int, int, str] | None = None
        self.ui = UiModel()
        self.displayOperationEvents: deque[dict[str, Any]] = deque(maxlen=4096)
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run_parser, name="SensorArrayParserWorker", daemon=True)
        self._baseline_session: BaselineSession | None = None
        self._ble_scan_results: list[dict[str, Any]] = []
        self._wifi_scan_results: list[dict[str, Any]] = []
        self._discovery_state = {"ble": "idle", "wifi": "idle"}
        self.lastBootTransition: dict[str, Any] = {
            "firstAttach": False,
            "bootChanged": False,
            "oldBootId": None,
            "newBootId": None,
        }
        self._legacyRowsTransaction: tuple[str, str, int] | None = None
        self.staleEventsDropped = 0
        self.adsFaults: deque[dict[str, Any]] = deque(maxlen=32)
        self.latestPreviewFrame: dict[str, Any] | None = None
        self._stagedFrames: list[tuple[float, Any]] = []
        self._consecutiveGateRejects = 0
        self._lastPeriodicTick = time.monotonic()

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self.transport.disconnect()
        self._stop.set()
        self._thread.join(timeout=2.0)
        if self.recorder.state in {"RECORDING", "ERROR"}:
            self.recorder.stop()
        self.rawLogs.close(clean=True)

    def connect_serial(self, port: str, baud: int, auto_reconnect: bool) -> None:
        self.invalidate_baseline("session changed")
        self.telemetry.begin_device(f"serial:{str(port).strip().lower()}")
        self.transport.connect_serial(port, baud, auto_reconnect)

    def connect_replay(self, path: str, speed: float = 1.0) -> None:
        self.invalidate_baseline("replay restart")
        self.telemetry.begin_device(f"replay:{str(path)}")
        self.transport.connect_replay(path, speed)

    def connect_ble(self, address: str, device_id: str = "", auto_reconnect: bool = True) -> None:
        self.invalidate_baseline("session changed")
        self.telemetry.begin_device(f"ble:{str(device_id or address).strip().lower()}")
        self.transport.connect_ble(address, device_id, auto_reconnect=auto_reconnect)

    def connect_wifi(self, host: str) -> None:
        self.invalidate_baseline("session changed")
        self.telemetry.begin_device(f"wifi:{str(host).strip().lower()}")
        self.transport.connect_wifi(host)

    def disconnect(self) -> None:
        self.invalidate_baseline("disconnect")
        self.telemetry.mark_connection_stale()
        self.commands.cancel_pending_wait("disconnected")
        self._stagedFrames.clear()
        self._lastBootstrapEpoch = None
        self.transport.disconnect()

    def request_rows(self, rows: int) -> None:
        try:
            self.commands.request_rows(rows, self.transport.send_command)
        except TransportWriteOutcomeUnknown:
            self.synchronizer.request_resync("rows_write_outcome_unknown")
            raise
        self._host_log("Commands", "info", f"ROWS={rows} requested; waiting for RCMD/RAPP")

    def request_measurement_mode(
        self,
        mode: str,
        measured_avdd_v: float | None = None,
        measured_avss_v: float | None = None,
    ) -> None:
        normalized = str(mode).strip().upper()
        normalized = {"CAPACITANCE": "CAP", "VOLTAGE": "VOLT", "RESISTANCE": "RES"}.get(normalized, normalized)
        if normalized not in {"CAP", "VOLT", "RES"}:
            raise ValueError("measurement mode must be CAP, VOLT, or RES")
        try:
            self.commands.request_mode(normalized, self.transport.send_command)
        except TransportWriteOutcomeUnknown:
            self.synchronizer.request_resync("mode_write_outcome_unknown")
            raise
        self._host_log("Commands", "info", f"MODE={normalized} requested; waiting for MACK/MAPP")

    def request_row_modes(self, modes: Any) -> None:
        try:
            record = self.commands.request_row_modes(modes, self.transport.send_command)
        except TransportWriteOutcomeUnknown:
            self.synchronizer.request_resync("rowmodes_write_outcome_unknown")
            raise
        self._host_log("Commands", "info", f"{record.command} requested; waiting for RMACK/RMAPP")

    def send_command(self, command: str) -> None:
        self.transport.send_command(command)
        self._host_log("Commands", "info", command)

    def set_display_mode(self, mode: str) -> None:
        selected = DisplayMode(mode)
        if selected == DisplayMode.DELTA_PERCENT and self.ui.baseline is None:
            self.ui.pendingDisplayMode = DisplayMode.DELTA_PERCENT
            self.capture_baseline()
            return
        self.ui.pendingDisplayMode = None
        self.ui.displayMode = selected

    def set_selection_from_cell(self, cell_name: str) -> None:
        try:
            row = int(cell_name.split("D", maxsplit=1)[0][1:])
            det = int(cell_name.split("D", maxsplit=1)[1])
            snap = self.matrixStore.snapshot()
            with self._lock:
                self.ui.selectionRevision += 1
                self.ui.selection = select_group(row, det, snap.activeRows, self.ui.selectionRevision)
        except Exception as exc:
            self._host_log("Selection", "warning", f"selection ignored: {exc}")
            raise ValueError(f"selection failed for {cell_name}: {exc}") from exc

    def clear_all(self) -> None:
        self.matrixStore.clear()
        self.rawLogs.clear_view()
        self.invalidate_baseline("clear all")
        self.ui.clearRevision += 1

    def start_ble_scan(self) -> None:
        threading.Thread(target=self._ble_scan_worker, name="SensorArrayBleDiscovery", daemon=True).start()

    def start_wifi_scan(self) -> None:
        threading.Thread(target=self._wifi_scan_worker, name="SensorArrayWifiDiscovery", daemon=True).start()

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return self._snapshot_unlocked()

    def _snapshot_unlocked(self) -> dict[str, Any]:
        now = time.time()
        matrix = self.matrixStore.snapshot()
        baseline_session = self._baseline_session
        baseline_progress = baseline_session.progress(time.monotonic_ns()) if baseline_session else 0.0
        command_snapshot = self.commands.snapshot()
        stats = self.stats.snapshot(stored_fps=0.0)
        selection = self.ui.selection
        with self._lock:
            selection, corrected = correct_selection(selection, matrix.activeRows, self.ui.selectionRevision + 1)
            if corrected:
                self.ui.selection = selection
                self.ui.selectionRevision = selection.selectionRevision
                self._host_log("Selection", "warning", "selection corrected after ROWS change")
        return {
            "matrix": {
                "revision": matrix.revision,
                "domain": matrix.domain,
                "activeRows": matrix.activeRows,
                "seq": matrix.seq,
                "timestampUs": matrix.timestampUs,
                "matrix": matrix.matrix.tolist(),
                "valid": matrix.valid.tolist(),
                "unit": matrix.unit,
                "sessionGeneration": matrix.sessionGeneration,
                "firmwareGeneration": matrix.firmwareGeneration,
                "requestId": matrix.requestId,
            },
            "selection": asdict(selection),
            "ui": {
                "displayMode": self.ui.displayMode.value,
                "pendingDisplayMode": self.ui.pendingDisplayMode.value if self.ui.pendingDisplayMode else None,
                "paused": self.ui.paused,
                "followLatest": self.ui.followLatest,
                "cellText": self.ui.cellText,
                "freezeColor": self.ui.freezeColor,
                "clearRevision": self.ui.clearRevision,
                "trendLatestN": self.ui.trendLatestN,
                "userOffsetsPf": self.offsets_payload(),
            },
            "baseline": {
                "status": self.baseline_status_code(),
                "label": self.ui.baselineStatus,
                "invalidReason": self.ui.baselineInvalidReason,
                "progress": baseline_progress,
                "frameCount": baseline_session.frameCount if baseline_session else (self.ui.baseline.frameCount if self.ui.baseline else 0),
                "rejectedFrameCount": baseline_session.rejectedFrameCount if baseline_session else (self.ui.baseline.rejectedFrameCount if self.ui.baseline else 0),
                "ready": self.ui.baseline is not None,
                "validCells": int(self.ui.baseline.validMask.sum()) if self.ui.baseline else 0,
                "pendingDisplayMode": self.ui.pendingDisplayMode.value if self.ui.pendingDisplayMode else None,
            },
            "battery": self.telemetry.battery_snapshot(now),
            "rail": self.telemetry.rail_snapshot(now),
            "commands": command_snapshot,
            "transport": dict(self.transport.status),
            "device": dict(self.deviceInfo),
            "bootstrap": self.synchronizer.snapshot(),
            "recording": self.recorder.snapshot(),
            "diagnostics": stats,
            "logs": self.rawLogs.snapshot(limit=300),
            "discovery": {
                "bleState": self._discovery_state["ble"],
                "bleResults": list(self._ble_scan_results),
                "wifiState": self._discovery_state["wifi"],
                "wifiResults": list(self._wifi_scan_results),
            },
        }

    def _run_parser(self) -> None:
        while not self._stop.is_set():
            try:
                item = self.inputQueue.get(timeout=0.05)
            except queue.Empty:
                self._safe_periodic_tick(force=True)
                continue

            try:
                if isinstance(item, TransportStateEvent):
                    with self._lock:
                        self._handle_transport_state_event(item)
                    self._safe_periodic_tick()
                    continue

                if self._is_stale_transport_epoch(item.sessionGeneration, item.ownerToken):
                    self.staleEventsDropped += 1
                    self.stats.record_reject("stale_session_generation")
                    self._safe_periodic_tick()
                    continue

                with self._lock:
                    self.stats.record_transport(len(item.rawPayload))
                    try:
                        events = self.registry.feed(item)
                    except Exception as exc:
                        self.stats.record_reject("parser_registry_error")
                        self._host_log("Parser", "error", f"PARSER_FEED_ERROR,error={exc}")
                        events = []
                    for event in events:
                        try:
                            self._handle_event(event)
                        except Exception as exc:
                            self.stats.record_reject("event_handler_error")
                            self._host_log(
                                "Parser",
                                "error",
                                f"EVENT_HANDLER_ERROR,type={type(event).__name__},error={exc}",
                            )
                self._safe_periodic_tick()
            except Exception as exc:  # pragma: no cover - defensive worker survival boundary
                self.stats.record_reject("worker_loop_error")
                self._host_log("Parser", "error", f"WORKER_LOOP_ERROR,error={exc}")

    def _safe_periodic_tick(self, *, force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self._lastPeriodicTick < 0.1:
            return
        self._lastPeriodicTick = now
        try:
            with self._lock:
                self.synchronizer.tick(now)
                if self.commands.timeout_old():
                    self.synchronizer.request_resync("command_timeout")
                timeout_events = self.registry.check_timeouts(time.monotonic_ns())
                for event in timeout_events:
                    self._handle_log_or_parser_error(event)
                self._expire_staged_frames(now)
                self._complete_baseline_if_due()
        except Exception as exc:
            self.stats.record_reject("periodic_tick_error")
            self._host_log("Parser", "error", f"PERIODIC_TICK_ERROR,error={exc}")

    def _handle_event(self, event: Any) -> None:
        connection_generation = int(self.transport.status.get("connectionGeneration", 0) or 0)
        if isinstance(event, (CapacitanceFrame, MeasurementFrame, MixedMeasurementFrame)):
            # Preserve capture-time connectionGeneration / bootId; only backfill
            # missing legacy v1 metadata without relabelling newer/older epochs.
            if event.connectionGeneration == 0 or event.bootId is None:
                event = replace(
                    event,
                    connectionGeneration=event.connectionGeneration or connection_generation,
                    bootId=self.commands.bootId if event.bootId is None else event.bootId,
                )
            if event.sourceTransport == "replay" and self.matrixStore.resyncRequired:
                self._establish_replay_frame_boundary(event)
        elif isinstance(event, BatteryTelemetry) and event.bootId is None:
            event = replace(event, bootId=self.commands.bootId)
        elif isinstance(event, RailTelemetry) and event.bootId is None:
            event = replace(event, bootId=self.commands.bootId)

        if isinstance(event, BootInfo):
            self._handle_boot_event(event)
        elif isinstance(event, PerformanceInfo):
            self._handle_performance_event(event)
        elif self._handle_device_status_event(event, connection_generation):
            pass
        elif isinstance(event, CapacitanceFrame):
            self._handle_capacitance_frame(event)
        elif isinstance(event, MeasurementFrame):
            self._handle_modern_measurement_frame(event)
        elif isinstance(event, MixedMeasurementFrame):
            self._handle_mixed_frame(event)
        elif isinstance(event, VoltageFrame):
            self.matrixStore.add_voltage(event)
            self.stats.record_frame()
        elif isinstance(event, ResistanceFrame):
            self.matrixStore.add_resistance(event)
            self.stats.record_frame()
        elif isinstance(event, BatteryTelemetry):
            self.telemetry.update_battery(event)
        elif isinstance(event, RailTelemetry):
            self.telemetry.update_rail(event)
            self.commands.observe_rail_telemetry(event)
        elif isinstance(event, (LogRecord, ParserErrorEvent)):
            self._handle_log_or_parser_error(event)
        elif isinstance(event, (CommandAccepted, CommandApplied, CommandTransactionEvent)):
            self._handle_command_event(event)

        # Synchronizer runs AFTER domain handlers so onComplete always sees
        # updated deviceInfo, CONFIG authority, commands, and matrixStore.
        self.synchronizer.handle(event)

    def _after_configuration_event(self, event: Any) -> None:
        """Subclass hook for ordered preference restoration after bootstrap."""

    def _measurement_mode_visual_reset(self) -> None:
        """Hook for the backend runtime's quantity-specific colour cache."""

    def offsets_payload(self) -> list[list[float]]:
        return [[float(value) for value in row] for row in self.ui.userOffsetsPf]

    def user_offsets_array(self) -> np.ndarray:
        return np.asarray(self.ui.userOffsetsPf, dtype=np.float64).reshape(8, 8)

    def _host_log(self, tag: str, severity: str, text: str) -> None:
        self.rawLogs.add(
            LogRecord(
                timestamp=time.time(),
                monotonicTime=time.monotonic_ns(),
                source="host",
                channel="host",
                tag=tag,
                severity=severity,
                rawText=text,
                parsedFields={},
                recognised=True,
                sessionGeneration=self.transport.sessions.generation,
            )
        )

    def _ble_scan_worker(self) -> None:
        self._discovery_state["ble"] = "discovering"
        self._ble_scan_results = [asdict(item) for item in scan_ble(10.0)]
        self._discovery_state["ble"] = "done"
        self._host_log("Discovery", "info", f"BLE scan found {len(self._ble_scan_results)} candidates")

    def _wifi_scan_worker(self) -> None:
        self._discovery_state["wifi"] = "discovering"
        self._wifi_scan_results = [asdict(item) for item in scan_wifi()]
        self._discovery_state["wifi"] = "done"
        self._host_log("Discovery", "info", f"Wi-Fi discovery found {len(self._wifi_scan_results)} candidates")
