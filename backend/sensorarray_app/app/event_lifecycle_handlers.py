from __future__ import annotations

import time
from dataclasses import asdict
from typing import Any

from sensorarray_app.domain.config_identity import (
    AdsFaultEvent,
    ConfigurationSnapshotEvent,
    PreviewFrameEvent,
)
from sensorarray_app.domain.lifecycle import classify_reset_reason
from sensorarray_app.domain.models import (
    BootInfo,
    BuildInfo,
    CalibrationInfo,
    CommandAccepted,
    CommandApplied,
    CommandTransactionEvent,
    FdcIsolationInfo,
    LogRecord,
    ParserErrorEvent,
    PerformanceInfo,
    ProtocolInfo,
    ReadyInfo,
    RecoveryEvent,
    RestartEvent,
    TransportStateEvent,
    UsbStreamInfo,
)


def _optional_nonnegative_int(value: Any) -> int | None:
    try:
        parsed = int(str(value), 0)
    except (TypeError, ValueError):
        return None
    return parsed if parsed >= 0 else None


class RuntimeLifecycleEventMixin:
    """Handles transport state epochs, CONFIG authority, boot/status telemetry, and commands."""

    def _is_stale_transport_epoch(self, session_generation: int, owner_token: str = "") -> bool:
        active_session = int(self.transport.status.get("sessionGeneration", 0) or 0)
        if int(session_generation) != active_session:
            return True
        active_owner = str(self.transport.status.get("ownerToken") or "")
        if active_owner and owner_token and owner_token != active_owner:
            return True
        return False

    def _handle_transport_state_event(self, item: TransportStateEvent) -> None:
        if self._is_stale_transport_epoch(item.sessionGeneration, item.ownerToken):
            self.staleEventsDropped += 1
            self.stats.record_reject("stale_transport_state")
            return

        if item.sessionGeneration != self.commands.sessionGeneration:
            self.registry.reset_connection()
            self.commands.reset_session(item.sessionGeneration)
            self._legacyRowsTransaction = None
            self._stagedFrames.clear()
            self._consecutiveGateRejects = 0
            self.adsFaults.clear()
            self.latestPreviewFrame = None
            self.deviceInfo["performance"] = {}
            self.deviceInfo["protocol"] = None
            self.deviceInfo["build"] = None
            self.deviceInfo["boot"] = None
            self.deviceInfo["ready"] = None
            self.deviceInfo["fdcIsolation"] = None
            self.deviceInfo["usbStream"] = None
            self.deviceInfo["calibration"] = None
            self.matrixStore.reset_session()
            if self.telemetry.deviceIdentity:
                self.telemetry.mark_connection_stale()
            else:
                self.telemetry.reset()

        state = str(item.state).upper()
        connection_generation = int(item.metadata.get("connectionGeneration", 0) or 0)
        if state in {"CONNECTED", "CONNECTION_RESET", "STREAMING"} and connection_generation != self._lastConnectionGeneration:
            previous_connection_generation = self._lastConnectionGeneration
            self.registry.reset_connection()
            self._legacyRowsTransaction = None
            self._stagedFrames.clear()
            self._consecutiveGateRejects = 0
            self.stats.begin_connection_epoch(
                source=item.source,
                boot_id=self.commands.bootId,
                connection_generation=connection_generation,
                reconnect=previous_connection_generation > 0,
            )
            self._lastConnectionGeneration = connection_generation
            self.commands.begin_connection(connection_generation)
            self.matrixStore.begin_connection(connection_generation, owner_token=item.ownerToken)
        if state == "SERIAL_RX_OVERFLOW":
            self.registry.reset_connection()
            self.stats.record_reject("SERIAL_RX_OVERFLOW")
            self.stats.record_host_transport_drop()
            self.synchronizer.request_resync("serial_rx_overflow")
        if state in {"DISCONNECTED", "ERROR", "FAILED", "RECONNECTING", "RECONNECT_WAIT", "UNSUPPORTED_BACKEND"}:
            self.telemetry.mark_connection_stale()
            self.commands.cancel_pending_wait(state)
            self._stagedFrames.clear()
            self.recorder.record_event(
                "TRANSPORT_DISCONNECT" if state == "DISCONNECTED" else "TRANSPORT_GAP",
                {
                    "transport": item.source,
                    "state": state,
                    "connectionGeneration": connection_generation,
                    "bootId": self.commands.bootId,
                    "message": item.message,
                },
            )
            self.synchronizer.stop()
        self.transport.apply_state_event(item)
        self._host_log("Transport", "info", f"{item.source} {item.state} {item.message}".strip())
        if state in {"CONNECTED", "STREAMING"} and item.source in {"serial", "ble", "wifi"}:
            bootstrap_epoch = (item.source, int(item.sessionGeneration), connection_generation, item.ownerToken)
            if self._lastBootstrapEpoch != bootstrap_epoch:
                self._lastBootstrapEpoch = bootstrap_epoch
                self.synchronizer.start(
                    item.source,
                    item.sessionGeneration,
                    connection_generation,
                    owner_token=item.ownerToken,
                )
                self.recorder.record_event(
                    "TRANSPORT_RECONNECT" if connection_generation > 1 else "TRANSPORT_CONNECT",
                    {
                        "transport": item.source,
                        "connectionGeneration": connection_generation,
                        "bootId": self.commands.bootId,
                    },
                )

    def _handle_boot_event(self, event: BootInfo) -> None:
        was_expected_restart = bool(self.commands.expectedRestart)
        expected_restart_command = self.commands.expectedRestartCommandType
        boot_result = self.commands.observe_boot(event.bootId)
        self.lastBootTransition = dict(boot_result)
        self.deviceInfo["boot"] = asdict(event)
        reset_classification = classify_reset_reason(
            event.reset,
            guard=event.guard,
            prev_stage=event.prevStage,
            expected_restart=was_expected_restart,
            expected_command=expected_restart_command,
        )
        lifecycle_kind = "DEVICE_REBOOT" if boot_result["bootChanged"] else (
            "FIRST_ATTACH" if boot_result["firstAttach"] else "TRANSPORT_RECONNECT"
        )
        lifecycle = {
            "kind": lifecycle_kind,
            "oldBootId": boot_result["oldBootId"],
            "newBootId": boot_result["newBootId"],
            "resetReason": event.reset,
            "resetCategory": reset_classification["category"],
            "resetLabel": reset_classification["label"],
            "resetSeverity": reset_classification["severity"],
            "powerRelated": reset_classification["powerRelated"],
            "stage": event.stage,
            "err": event.err,
            "prevStage": event.prevStage,
            "prevErr": event.prevErr,
            "prevSeq": event.seq,
            "prevHeap": event.prevHeap,
            "guard": event.guard,
            "autoRestarts": event.autoRestarts,
            "expected": was_expected_restart,
            "timestamp": time.time(),
        }
        self.deviceInfo["lifecycleEvents"] = [*self.deviceInfo["lifecycleEvents"][-99:], lifecycle]
        self.recorder.record_event(lifecycle_kind, lifecycle)
        if boot_result["bootChanged"]:
            self.deviceInfo["ready"] = None
            self.deviceInfo["performance"] = {}
            self.deviceInfo["fdcIsolation"] = None
            self.deviceInfo["usbStream"] = None
            self.deviceInfo["calibration"] = None
            self._stagedFrames.clear()
            self._consecutiveGateRejects = 0
            self.matrixStore.observe_device_reboot(event.bootId)
            self.synchronizer.request_resync("unexpected_reboot")
        else:
            self.matrixStore.observe_boot_identity(event.bootId)
        if hasattr(self.telemetry, "observe_boot"):
            self.telemetry.observe_boot(event.bootId)

    def _handle_performance_event(self, event: PerformanceInfo) -> None:
        self.deviceInfo["performance"] = {**self.deviceInfo.get("performance", {}), event.kind: asdict(event)}
        source = event.sourceTransport or str(self.transport.status.get("transport", "unknown"))
        connection_generation = int(self.transport.status.get("connectionGeneration", 0) or 0)
        if (
            event.kind == "SF50"
            and event.sequenceStart is not None
            and event.sequenceEnd is not None
            and event.frameCount is not None
            and event.invalidFrames is not None
        ):
            self.stats.record_firmware_output_window(
                source=source,
                boot_id=self.commands.bootId,
                connection_generation=connection_generation,
                sequence_start=event.sequenceStart,
                sequence_end=event.sequenceEnd,
                frame_count=event.frameCount,
                invalid_frames=event.invalidFrames,
                firmware_drops=event.firmwareDrops or 0,
            )
        if event.kind == "PERF":
            published = _optional_nonnegative_int(event.rawFields.get("pub"))
            fresh = _optional_nonnegative_int(event.rawFields.get("fresh"))
            performance_sequence_end = _optional_nonnegative_int(event.rawFields.get("frames"))
            if published is not None and fresh is not None:
                self.stats.record_firmware_performance_counters(
                    source=source,
                    boot_id=self.commands.bootId,
                    connection_generation=connection_generation,
                    published_frames=published,
                    fresh_frames=fresh,
                    sequence_end=performance_sequence_end,
                )
            for metric in ("dropOut", "usbDrop", "lifeDrop", "queueDrop"):
                total = _optional_nonnegative_int(event.rawFields.get(metric))
                if total is not None:
                    self.stats.record_firmware_drop_report(
                        f"{source}:{self.commands.bootId}:{metric}",
                        total,
                        source=source,
                        boot_id=self.commands.bootId,
                        connection_generation=connection_generation,
                        attribute_sequence=(
                            metric == "dropOut"
                            or (metric == "usbDrop" and source.lower() == "serial")
                        ),
                        baseline_first=True,
                        sequence_end=performance_sequence_end,
                    )
        if event.kind == "BL50" and source.lower() == "ble":
            data_drops = _optional_nonnegative_int(event.rawFields.get("dropD"))
            if data_drops is not None:
                self.stats.record_firmware_drop_report(
                    f"{source}:{self.commands.bootId}:bleDataDrop",
                    data_drops,
                    source=source,
                    boot_id=self.commands.bootId,
                    connection_generation=connection_generation,
                    attribute_sequence=True,
                    baseline_first=True,
                )

    def _handle_device_status_event(self, event: Any, connection_generation: int) -> bool:
        if isinstance(event, ReadyInfo):
            self.deviceInfo["ready"] = asdict(event)
            return True
        if isinstance(event, ProtocolInfo):
            self.deviceInfo["protocol"] = asdict(event)
            self.registry.set_require_identity(bool(event.supportsConfigIdentity))
            return True
        if isinstance(event, BuildInfo):
            self.deviceInfo["build"] = asdict(event)
            return True
        if isinstance(event, FdcIsolationInfo):
            self.deviceInfo["fdcIsolation"] = asdict(event)
            return True
        if isinstance(event, UsbStreamInfo):
            self.deviceInfo["usbStream"] = asdict(event)
            if str(event.state).lower() == "applied":
                self.stats.begin_output_policy(
                    source=str(self.transport.status.get("transport", "serial")),
                    boot_id=self.commands.bootId,
                    connection_generation=int(self.transport.status.get("connectionGeneration", 0) or 0),
                )
                self.commands.observe_action_state("usb_stream", event.mode)
            self._after_configuration_event(event)
            return True
        if isinstance(event, CalibrationInfo):
            self.deviceInfo["calibration"] = asdict(event)
            return True
        if isinstance(event, RecoveryEvent):
            self.deviceInfo["recovery"] = asdict(event)
            self.recorder.record_event("RECOVERY", asdict(event))
            return True
        if isinstance(event, RestartEvent):
            self.deviceInfo["restart"] = asdict(event)
            if str(event.phase).lower() == "restarting":
                self.recorder.record_event(
                    "EXPECTED_RESTART",
                    {
                        "requestId": event.requestId,
                        "commandKind": event.kind,
                        "oldBootId": self.commands.bootId,
                        "connectionGeneration": connection_generation,
                    },
                )
                self.transport.request_expected_restart_reconnect()
            return True
        if isinstance(event, ConfigurationSnapshotEvent):
            self._handle_configuration_snapshot_event(event)
            return True
        if isinstance(event, PreviewFrameEvent):
            self.latestPreviewFrame = asdict(event)
            return True
        if isinstance(event, AdsFaultEvent):
            self.adsFaults.append(asdict(event))
            self.recorder.record_event(event.kind, asdict(event))
            if event.kind == "ADSFAULT":
                self.synchronizer.request_resync("ads_fault")
            return True
        return False

    def _handle_configuration_snapshot_event(self, event: ConfigurationSnapshotEvent) -> None:
        outcome = self.commands.apply_config_snapshot(event)
        if not outcome.get("installed"):
            return
        authority = outcome["authority"]
        self.matrixStore.install_authority(authority, owner_token=event.ownerToken)
        self._consecutiveGateRejects = 0
        if outcome.get("modeChanged"):
            self.invalidate_baseline("CONFIG authority mode changed")
            self._measurement_mode_visual_reset()
        self.recorder.record_event(
            "CONFIG_APPLIED",
            {
                "session": authority.sessionId,
                "bootId": authority.bootId,
                "rev": authority.revision,
                "boundary": authority.appliedFrameBoundary,
                "mode": authority.mode,
                "rows": authority.rows,
            },
        )
        self._drain_staged_frames(authority)
        self._after_configuration_event(event)

    def _handle_command_event(self, event: CommandAccepted | CommandApplied | CommandTransactionEvent) -> None:
        if isinstance(event, CommandAccepted):
            self.commands.accept(event)
            self._legacyRowsTransaction = ("accepted", event.rawText, int(event.sessionGeneration))
            return
        if isinstance(event, CommandApplied):
            pending_rows = self.commands.pendingRows
            pending_request_id = self.commands.rowsRequestId
            self.commands.apply(event)
            rows_applied = (
                pending_rows is not None
                and event.newRows == pending_rows
                and event.commandId == pending_request_id
                and self.commands.pendingRows is None
            )
            if rows_applied:
                self.commands.invalidate_authority("rows_applied")
                self.matrixStore.apply_rows(
                    self.commands.activeRows,
                    event.generation,
                    event.commandId,
                    event.seq,
                )
                self.invalidate_baseline("ROWS applied")
                self.recorder.record_event(
                    "ROWS_APPLIED",
                    {"rows": self.commands.activeRows, "generation": event.generation, "requestId": event.commandId},
                )
                if self.synchronizer.protocol is not None and self.synchronizer.protocol.supportsConfigQuery:
                    self.synchronizer.request_resync("rows_applied")
            self._after_configuration_event(event)
            self._legacyRowsTransaction = ("applied", event.rawText, int(event.sessionGeneration))
            return
        compatibility_key = (str(event.phase).lower(), event.rawText, int(event.sessionGeneration))
        if str(event.commandType).lower() == "rows" and compatibility_key == self._legacyRowsTransaction:
            self._legacyRowsTransaction = None
            return
        previous_mode = self.commands.appliedMode
        result = self.commands.handle(event)
        if result.get("needsConfigResync"):
            self.synchronizer.request_resync(str(result.get("reason") or "outcome_query_required"))
        if self.commands.authoritativeStateKnown and self.matrixStore.resyncRequired:
            self.matrixStore.complete_resync(
                mode=self.commands.appliedMode,
                rows=self.commands.activeRows,
                row_modes=self.commands.appliedRowModes,
                rows_generation=self.commands.rowsGeneration,
                rows_request_id=self.commands.rowsAppliedRequestId,
                rows_frame_seq=self.commands.rowsFrameSeq,
                mode_generation=self.commands.modeGeneration,
                mode_request_id=self.commands.modeRequestId,
                profile_generation=self.commands.rowModeGeneration,
                profile_request_id=self.commands.rowModeRequestId,
            )
        if result.get("modeApplied"):
            self.matrixStore.apply_measurement_mode(
                self.commands.appliedMode,
                self.commands.modeGeneration,
                self.commands.modeRequestId,
                self.commands.modeFrameSeq,
            )
            if self.commands.appliedMode != previous_mode:
                self.invalidate_baseline("measurement mode changed")
            self._measurement_mode_visual_reset()
            self.recorder.record_event(
                "MODE_APPLIED",
                {
                    "mode": self.commands.appliedMode,
                    "generation": self.commands.modeGeneration,
                    "requestId": self.commands.modeRequestId,
                },
            )
        if result.get("rowModesApplied"):
            self.matrixStore.apply_row_modes(
                self.commands.appliedRowModes,
                self.commands.rowModeGeneration,
                self.commands.rowModeRequestId,
                self.commands.rowModeFrameSeq,
            )
            self.invalidate_baseline("row measurement modes changed")
            self._measurement_mode_visual_reset()
            self.recorder.record_event(
                "ROWMODES_APPLIED",
                {
                    "profile": list(self.commands.appliedRowModes),
                    "generation": self.commands.rowModeGeneration,
                    "requestId": self.commands.rowModeRequestId,
                },
            )
        if result.get("railApplied") and self.commands.desiredModeAfterRail:
            desired_mode = self.commands.desiredModeAfterRail
            self.commands.desiredModeAfterRail = None
            self.commands.pendingMode = None
            try:
                self.commands.request_mode(desired_mode, self.transport.send_command)
                self._host_log("Commands", "info", f"External rail applied; MODE={desired_mode} sent")
            except Exception as exc:
                self.commands.transitionState = "error"
                self.commands.modeError = str(exc)
        elif result.get("railApplied") and self.commands.desiredRowModesAfterRail is not None:
            desired_row_modes = self.commands.desiredRowModesAfterRail
            self.commands.desiredRowModesAfterRail = None
            self.commands.pendingRowModes = None
            try:
                self.commands.request_row_modes(desired_row_modes, self.transport.send_command)
                self._host_log("Commands", "info", "External rail applied; ROWMODES sent")
            except Exception as exc:
                self.commands.rowModeTransitionState = "error"
                self.commands.rowModeError = str(exc)
        if (
            result.get("refreshConfigAuthority")
            and self.synchronizer.protocol is not None
            and self.synchronizer.protocol.supportsConfigQuery
        ):
            self.synchronizer.request_resync("config_terminal_update")
        self._after_configuration_event(event)

    def _handle_log_or_parser_error(self, event: LogRecord | ParserErrorEvent) -> None:
        if isinstance(event, LogRecord):
            self.rawLogs.add(event)
            if event.tag == "MFAULT":
                self.synchronizer.request_resync("mfault")
            if event.tag == "WIRE_INTERLEAVE":
                self.stats.record_wire_interleave_recovery(
                    dropped_pending_frame=event.parsedFields.get("droppedPendingFrame") == "1"
                )
            if event.tag == "TXDROP":
                reported = _optional_nonnegative_int(event.parsedFields.get("drop"))
                if reported is not None:
                    self.stats.record_firmware_drop_report(
                        f"{event.source}:{event.parsedFields.get('ch', 'unknown')}",
                        reported,
                    )
            return
        self.stats.record_reject(event.reason)
        if "crc" in event.reason.lower():
            self.stats.crcFailures += 1
        self.rawLogs.add(
            LogRecord(
                timestamp=time.time(),
                monotonicTime=time.monotonic_ns(),
                source=event.source,
                channel=event.channel,
                tag="PARSER",
                severity="error",
                rawText=f"{event.reason}: {event.detail} {event.rawText}".strip(),
                parsedFields={"reason": event.reason},
                recognised=True,
                sessionGeneration=event.sessionGeneration,
            )
        )
