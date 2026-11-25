from __future__ import annotations

import itertools
import time
from typing import Any, Callable

from sensorarray_app.domain.models import CommandAccepted, CommandApplied, CommandTransactionEvent
from sensorarray_app.services.command_handlers import CommandDomainHandlersMixin
from sensorarray_app.services.command_records import (
    CommandLedgerMixin,
    CommandRecord,
    _normalize_mode,
    _normalize_row_modes,
    _record_payload,
)


class CommandService(CommandLedgerMixin, CommandDomainHandlersMixin):
    """Correlates accepted/applied firmware transactions by request ID."""

    def __init__(self):
        self._ids = itertools.count(1)
        self._commands: dict[int, CommandRecord] = {}
        self.requestedRows: int | None = None
        self.activeRows = 8
        self.pendingRows: int | None = None
        self.rowsRequestId: int | None = None
        self.rowsGeneration: int | None = None
        self.rowsAppliedRequestId: int | None = None
        self.rowsFrameSeq: int | None = None
        self.appliedMode = "CAP"
        self.pendingMode: str | None = None
        self.transitionState = "applied"
        self.modeRequestId: int | None = None
        self.modeGeneration: int | None = None
        self.modeFrameSeq: int | None = None
        self.modeError = ""
        self.modePendingSince: float | None = None
        self.appliedRowModes: tuple[str, ...] = ("CAP",) * 8
        self.pendingRowModes: tuple[str, ...] | None = None
        self.rowModeRequestId: int | None = None
        self.rowModeGeneration: int | None = None
        self.rowModeFrameSeq: int | None = None
        self.rowModeTransitionState = "applied"
        self.rowModeError = ""
        self.rowModePendingSince: float | None = None
        self.deviceState = "CAPACITANCE"
        self.railConfigured = False
        self.railState = "unconfigured"
        self.railRequestId: int | None = None
        self.measuredAvddV: float | None = None
        self.measuredAvssV: float | None = None
        self.desiredModeAfterRail: str | None = None
        self.adsDiagnostics: dict[str, Any] = {
            "state": "idle",
            "requestId": None,
            "identity": {},
            "check": {},
            "statistics": {},
            "error": "",
        }
        self.sessionGeneration = 0
        self.connectionGeneration = 0
        self.bootId: int | None = None
        self.previousBootId: int | None = None
        self.authoritativeStateKnown = False
        self.syncState = "not_attached"
        self.resyncRequired = False
        self.expectedRestart = False
        self.expectedRestartRequestId: int | None = None
        self.expectedRestartCommandType: str | None = None
        self.protocolWarnings: list[str] = []
        self._syncSeen = {"mode": False, "rows": False, "row_modes": False}

    def reset_session(self, session_generation: int) -> None:
        self.sessionGeneration = int(session_generation)
        self.authoritativeStateKnown = False
        self.syncState = "awaiting_bootstrap"
        self.resyncRequired = True
        self._syncSeen = {"mode": False, "rows": False, "row_modes": False}
        self.adsDiagnostics = {
            "state": "awaiting_resync",
            "requestId": None,
            "identity": {},
            "check": {},
            "statistics": {},
            "error": "",
        }
        self._mark_inflight_outcome_unknown()
        if self.pendingMode is not None:
            self.transitionState = "outcome_unknown"
        if self.pendingRowModes is not None:
            self.rowModeTransitionState = "outcome_unknown"
        if self.pendingRows is not None:
            self.protocolWarnings.append("ROWS outcome unknown after connection change")

    def begin_connection(self, connection_generation: int) -> None:
        self.connectionGeneration = int(connection_generation)
        self.authoritativeStateKnown = False
        self.syncState = "bootstrapping"
        self.resyncRequired = True
        self._syncSeen = {"mode": False, "rows": False, "row_modes": False}
        self._mark_inflight_outcome_unknown()
        if self.pendingMode is not None:
            self.transitionState = "outcome_unknown"
        if self.pendingRowModes is not None:
            self.rowModeTransitionState = "outcome_unknown"

    def request_rows(self, rows: int, sender: Callable[[str], None]) -> CommandRecord:
        if not (1 <= int(rows) <= 8):
            raise ValueError("ROWS must be 1..8")
        record = self._new_record("rows", f"ROWS={int(rows)}", int(rows))
        self.requestedRows = int(rows)
        self.pendingRows = int(rows)
        self.rowsRequestId = None
        self._send(record, sender)
        return record

    def request_mode(self, mode: str, sender: Callable[[str], None]) -> CommandRecord:
        normalized = _normalize_mode(mode)
        if self.pendingMode is not None:
            raise RuntimeError("a measurement mode transaction is already pending")
        if self.pendingRowModes is not None:
            raise RuntimeError("a row-mode profile transaction is already pending")
        record = self._new_record("mode", f"MODE={normalized}", normalized)
        self.pendingMode = normalized
        self.transitionState = "requested"
        self.modeRequestId = None
        self.modeError = ""
        self.modePendingSince = time.time()
        self._send(record, sender)
        return record

    def request_row_modes(self, modes: Any, sender: Callable[[str], None]) -> CommandRecord:
        """Request one atomic eight-row measurement profile transaction."""

        normalized = _normalize_row_modes(modes)
        if self.pendingRowModes is not None:
            raise RuntimeError("a row-mode profile transaction is already pending")
        if self.pendingMode is not None:
            raise RuntimeError("a measurement mode transaction is already pending")
        encoded = "".join({"CAP": "C", "VOLT": "V", "RES": "R"}[mode] for mode in normalized)
        record = self._new_record("row_modes", f"ROWMODES={encoded}", normalized)
        self.pendingRowModes = normalized
        self.rowModeRequestId = None
        self.rowModeTransitionState = "requested"
        self.rowModeError = ""
        self.rowModePendingSince = time.time()
        self._send(record, sender)
        return record

    def request_rail(
        self,
        avdd_uv: int,
        avss_uv: int,
        sender: Callable[[str], None],
        desired_mode: str | None = None,
    ) -> CommandRecord:
        if int(avdd_uv) <= 0 or int(avss_uv) >= 0:
            raise ValueError("RAILCFG requires positive AVDD and negative AVSS in integer microvolts")
        rail_span_uv = int(avdd_uv) - int(avss_uv)
        if not 3_500_000 <= rail_span_uv <= 6_000_000:
            raise ValueError("RAILCFG AVDD-AVSS span must be between 3.5 V and 6.0 V")
        requested = {"avddUv": int(avdd_uv), "avssUv": int(avss_uv)}
        record = self._new_record("rail", f"RAILCFG={int(avdd_uv)},{int(avss_uv)}", requested)
        self.railConfigured = False
        self.railState = "requested"
        self.railRequestId = None
        self.measuredAvddV = int(avdd_uv) / 1_000_000.0
        self.measuredAvssV = int(avss_uv) / 1_000_000.0
        self.desiredModeAfterRail = _normalize_mode(desired_mode) if desired_mode else None
        if self.desiredModeAfterRail:
            self.pendingMode = self.desiredModeAfterRail
            self.transitionState = "configuring_rail"
        self._send(record, sender)
        return record

    def record_action(self, command_type: str, command: str, requested_value: Any, sender: Callable[[str], None]) -> CommandRecord:
        record = self._new_record(command_type, command, requested_value)
        self._send(record, sender)
        return record

    def accept(self, event: CommandAccepted) -> None:
        generic = CommandTransactionEvent(
            commandType="rows",
            phase="accepted",
            requestId=event.commandId,
            state="accepted",
            oldValue=event.oldRows,
            requestedValue=event.requestedRows,
            appliedValue=None,
            generation=event.generation,
            frameSeq=None,
            error=None,
            rawFields={},
            sessionGeneration=event.sessionGeneration,
            rawText=event.rawText,
        )
        self.handle(generic)

    def apply(self, event: CommandApplied) -> None:
        generic = CommandTransactionEvent(
            commandType="rows",
            phase="applied",
            requestId=event.commandId,
            state="applied",
            oldValue=event.oldRows,
            requestedValue=event.newRows,
            appliedValue=event.newRows,
            generation=event.generation,
            frameSeq=event.seq,
            error=None,
            rawFields={},
            sessionGeneration=event.sessionGeneration,
            rawText=event.rawText,
        )
        self.handle(generic)

    def handle(self, event: CommandTransactionEvent) -> dict[str, Any]:
        if int(event.sessionGeneration) != self.sessionGeneration:
            return {"modeApplied": False, "railApplied": False, "ignoredOldSession": True}
        command_type = str(event.commandType).lower()
        phase = str(event.phase).lower()

        rejected = self._validate_mode_or_profile_event(command_type, phase, event)
        if rejected is not None:
            return rejected

        record = self._match_record(command_type, event)
        now = time.time()
        if record is not None:
            record.firmwareId = event.requestId if event.requestId is not None else record.firmwareId
            record.rawFields = dict(event.rawFields)
            record.message = event.rawText
            record.generation = event.generation
            record.frameSeq = event.frameSeq
            if phase in {"accepted", "checking"}:
                record.state = "ACCEPTED"
                record.acceptedTime = now
                record.error = ""
                record.outcomeSource = "wire"
                record.acceptedMessage = event.rawText
                record.acceptedRawFields = dict(event.rawFields)
            elif phase in {"applied", "complete", "completed"}:
                record.state = "APPLIED" if phase == "applied" else "COMPLETED"
                record.appliedTime = now
                record.appliedValue = event.appliedValue
                record.error = ""
                record.outcomeSource = "wire"
                record.terminalMessage = event.rawText
                record.terminalRawFields = dict(event.rawFields)
            elif phase == "restarting":
                record.state = "EXPECTED_RESTART"
                record.acceptedTime = record.acceptedTime or now
                record.error = ""
                record.outcomeSource = "wire"
                record.terminalMessage = event.rawText
                record.terminalRawFields = dict(event.rawFields)
                self.mark_expected_restart(event.requestId, command_type=command_type)
            elif phase in {"error", "failed", "rejected"}:
                record.state = "ERROR"
                record.error = str(event.error or event.state or "firmware rejected command")
                record.terminalMessage = event.rawText
                record.terminalRawFields = dict(event.rawFields)

        result: dict[str, Any] = {"modeApplied": False, "rowModesApplied": False, "railApplied": False}
        if record is None and phase in {"applied", "complete", "completed", "failed", "rejected", "error"}:
            if command_type in {"mode", "row_modes", "rows", "rail", "fdc_isolation", "restart", "recover"}:
                self.protocolWarnings.append(f"terminal without local acceptance: {command_type} id={event.requestId}")
                result["unsolicitedTerminal"] = True
        if record is not None and phase in {"applied", "complete", "completed", "failed", "rejected", "error"}:
            record.terminalCount += 1
            if record.terminalCount > 1:
                warning = f"duplicate terminal for {command_type} id={event.requestId}"
                self.protocolWarnings.append(warning)
                result["duplicateTerminal"] = True
        if command_type == "rows":
            self._handle_rows(event)
        elif command_type == "mode":
            result["modeApplied"] = self._handle_mode(event)
        elif command_type == "row_modes":
            result["rowModesApplied"] = self._handle_row_modes(event)
        elif command_type == "rail":
            result["railApplied"] = self._handle_rail(event)
        elif command_type == "ads_check":
            self._handle_ads_check(event)
        elif command_type == "ads_identity":
            self.adsDiagnostics["identity"] = dict(event.rawFields)
        elif command_type == "device_state" and phase == "snapshot":
            self._handle_state_snapshot(event.rawFields)
        return result

    def observe_boot(self, boot_id: int) -> dict[str, Any]:
        new_boot_id = int(boot_id)
        old_boot_id = self.bootId
        changed = old_boot_id is not None and old_boot_id != new_boot_id
        first_attach = old_boot_id is None
        self.previousBootId = old_boot_id if changed else self.previousBootId
        self.bootId = new_boot_id
        if changed:
            for record in self._commands.values():
                if record.state not in {"REQUESTED", "ACCEPTED", "OUTCOME_UNKNOWN", "EXPECTED_RESTART"}:
                    continue
                if self.expectedRestart and (
                    self.expectedRestartRequestId is None or record.firmwareId == self.expectedRestartRequestId
                ):
                    record.state = "COMPLETED_AFTER_REBOOT"
                    record.appliedTime = time.time()
                    record.outcomeSource = "boot_resync"
                else:
                    record.state = "ABORTED_BY_REBOOT"
                    record.error = f"Device rebooted ({old_boot_id} -> {new_boot_id})"
            self.pendingMode = None
            self.pendingRowModes = None
            self.pendingRows = None
            self.transitionState = "aborted_by_reboot"
            self.rowModeTransitionState = "aborted_by_reboot"
            self.modeRequestId = None
            self.rowModeRequestId = None
            self.rowsRequestId = None
            self.rowsGeneration = None
            self.rowsAppliedRequestId = None
            self.rowsFrameSeq = None
            self.modeGeneration = None
            self.rowModeGeneration = None
            self.railConfigured = False
            self.railState = "unknown_after_reboot"
            self.expectedRestart = False
            self.expectedRestartRequestId = None
            self.expectedRestartCommandType = None
        self.authoritativeStateKnown = False
        self.syncState = "querying_authoritative_state"
        return {"firstAttach": first_attach, "bootChanged": changed, "oldBootId": old_boot_id, "newBootId": new_boot_id}

    def mark_expected_restart(self, request_id: int | None, *, command_type: str = "restart") -> None:
        self.expectedRestart = True
        self.expectedRestartRequestId = request_id
        self.expectedRestartCommandType = str(command_type).lower()
        record = self._match_record(
            command_type,
            CommandTransactionEvent(commandType=command_type, phase="accepted", requestId=request_id),
        )
        if record is not None:
            record.state = "EXPECTED_RESTART"

    def resync_authoritative(
        self,
        *,
        mode: str | None = None,
        rows: int | None = None,
        row_modes: Any | None = None,
        mode_generation: int | None = None,
        mode_request_id: int | None = None,
        profile_generation: int | None = None,
        profile_request_id: int | None = None,
    ) -> dict[str, Any]:
        result: dict[str, Any] = {}
        if mode is not None:
            normalized_mode = _normalize_mode(mode)
            if self.pendingMode is not None:
                matching = normalized_mode == self.pendingMode
                self._resolve_unknown_records("mode", matching)
                result["modeOutcome"] = "RESYNC_CONFIRMED_APPLIED" if matching else "RESYNC_CONFIRMED_NOT_APPLIED"
                self.pendingMode = None
            self.appliedMode = normalized_mode
            self.modeGeneration = mode_generation
            self.modeRequestId = mode_request_id
            self.transitionState = "resync_confirmed"
            self.deviceState = {"CAP": "CAPACITANCE", "VOLT": "VOLTAGE", "RES": "RESISTANCE"}[normalized_mode]
            self._syncSeen["mode"] = True
        if rows is not None:
            active_rows = int(rows)
            if not 1 <= active_rows <= 8:
                raise ValueError("authoritative ROWS must be 1..8")
            if self.pendingRows is not None:
                self._resolve_unknown_records("rows", active_rows == self.pendingRows)
                self.pendingRows = None
            self.activeRows = active_rows
            self._syncSeen["rows"] = True
        if row_modes is not None:
            normalized_profile = _normalize_row_modes(row_modes)
            if self.pendingRowModes is not None:
                matching = normalized_profile == self.pendingRowModes
                self._resolve_unknown_records("row_modes", matching)
                result["rowModesOutcome"] = "RESYNC_CONFIRMED_APPLIED" if matching else "RESYNC_CONFIRMED_NOT_APPLIED"
                self.pendingRowModes = None
            self.appliedRowModes = normalized_profile
            self.rowModeGeneration = profile_generation
            self.rowModeRequestId = profile_request_id
            self.rowModeTransitionState = "resync_confirmed"
            self._syncSeen["row_modes"] = True
        self.authoritativeStateKnown = all(self._syncSeen.values())
        if self.authoritativeStateKnown:
            self.syncState = "synced"
            self.resyncRequired = False
        return result

    def measurement_snapshot(self) -> dict[str, Any]:
        self.timeout_old()
        return {
            "appliedMode": self.appliedMode,
            "pendingMode": self.pendingMode,
            "transitionState": self.transitionState,
            "requestId": self.modeRequestId,
            "generation": self.modeGeneration,
            "frameSeq": self.modeFrameSeq,
            "error": self.modeError,
            "deviceState": self.deviceState,
            "bootId": self.bootId,
            "connectionGeneration": self.connectionGeneration,
            "authoritativeStateKnown": self.authoritativeStateKnown,
            "syncState": self.syncState,
            "resyncRequired": self.resyncRequired,
            "expectedRestart": self.expectedRestart,
            "protocolWarnings": list(self.protocolWarnings[-20:]),
            "rowProfile": {
                "appliedModes": list(self.appliedRowModes),
                "pendingModes": list(self.pendingRowModes) if self.pendingRowModes is not None else None,
                "transitionState": self.rowModeTransitionState,
                "requestId": self.rowModeRequestId,
                "generation": self.rowModeGeneration,
                "frameSeq": self.rowModeFrameSeq,
                "error": self.rowModeError,
            },
            "rail": {
                "configured": self.railConfigured,
                "state": self.railState,
                "requestId": self.railRequestId,
                "measuredAvddV": self.measuredAvddV,
                "measuredAvssV": self.measuredAvssV,
            },
        }

    def snapshot(self) -> dict[str, Any]:
        self.timeout_old()
        latest = max(self._commands.values(), key=lambda item: item.localId, default=None)
        return {
            "requestedRows": self.requestedRows,
            "activeRows": self.activeRows,
            "pendingRows": self.pendingRows,
            "rowsRequestId": self.rowsRequestId,
            "rowsGeneration": self.rowsGeneration,
            "rowsAppliedRequestId": self.rowsAppliedRequestId,
            "rowsFrameSeq": self.rowsFrameSeq,
            "latestCommand": _record_payload(latest) if latest else None,
            "transactions": [_record_payload(item) for item in sorted(self._commands.values(), key=lambda item: item.localId)[-20:]],
        }


__all__ = ["CommandRecord", "CommandService"]
