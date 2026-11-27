from __future__ import annotations

import itertools
import time
from typing import Any, Callable

from sensorarray_app.domain.config_identity import (
    ConfigurationSnapshotEvent,
    FirmwareConfigIdentity,
    describe_esp_error,
)
from sensorarray_app.domain.models import CommandAccepted, CommandApplied, CommandTransactionEvent
from sensorarray_app.domain.status_models import RailTelemetry
from sensorarray_app.services.command_handlers import CommandDomainHandlersMixin
from sensorarray_app.services.command_records import (
    CommandLedgerMixin,
    CommandRecord,
    _normalize_mode,
    _normalize_row_modes,
    _record_payload,
)
from sensorarray_app.services.config_arbiter import ConfigArbiter


class CommandService(CommandLedgerMixin, CommandDomainHandlersMixin):
    """Correlates accepted/applied firmware transactions & authoritative CONFIG snapshots."""

    def __init__(self):
        self._ids = itertools.count(1)
        self._commands: dict[int, CommandRecord] = {}
        self.arbiter = ConfigArbiter()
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
        self.desiredRowModesAfterRail: tuple[str, ...] | None = None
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

    @staticmethod
    def _monotonic() -> float:
        return time.monotonic()

    @property
    def currentAuthority(self) -> FirmwareConfigIdentity | None:
        return self.arbiter.state.currentAuthority

    def invalidate_authority(self, reason: str) -> bool:
        had_authority = self.arbiter.state.currentAuthority is not None
        self.arbiter.state.currentAuthority = None
        self.arbiter.state.unresolvedReason = str(reason)
        return had_authority

    def reset_session(self, session_generation: int) -> None:
        self.sessionGeneration = int(session_generation)
        self.authoritativeStateKnown = False
        self.syncState = "awaiting_bootstrap"
        self.resyncRequired = True
        self._syncSeen = {"mode": False, "rows": False, "row_modes": False}
        self.arbiter.reset_session()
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
        self.arbiter.reset_for_connection()
        self._mark_inflight_outcome_unknown()
        if self.pendingMode is not None:
            self.transitionState = "outcome_unknown"
        if self.pendingRowModes is not None:
            self.rowModeTransitionState = "outcome_unknown"

    def request_rows(self, rows: int, sender: Callable[[str], None]) -> CommandRecord:
        if not (1 <= int(rows) <= 8):
            raise ValueError("ROWS must be 1..8")
        self.arbiter.ensure_single_writer(
            "rows",
            pending_mode=self.pendingMode,
            pending_row_modes=self.pendingRowModes,
            pending_rows=self.pendingRows,
        )
        record = self._new_record("rows", f"ROWS={int(rows)}", int(rows))
        self.requestedRows = int(rows)
        self.pendingRows = int(rows)
        self.rowsRequestId = None
        self._send(record, sender)
        return record

    def request_mode(self, mode: str, sender: Callable[[str], None]) -> CommandRecord:
        normalized = _normalize_mode(mode)
        self.arbiter.ensure_single_writer(
            "mode",
            pending_mode=self.pendingMode,
            pending_row_modes=self.pendingRowModes,
            pending_rows=self.pendingRows,
        )
        record = self._new_record("mode", f"MODE={normalized}", normalized)
        self.pendingMode = normalized
        self.transitionState = "requested"
        self.modeRequestId = None
        self.modeError = ""
        self.modePendingSince = self._monotonic()
        self._send(record, sender)
        return record

    def request_row_modes(self, modes: Any, sender: Callable[[str], None]) -> CommandRecord:
        """Request one atomic eight-row measurement profile transaction."""

        normalized = _normalize_row_modes(modes)
        self.arbiter.ensure_single_writer(
            "row_modes",
            pending_mode=self.pendingMode,
            pending_row_modes=self.pendingRowModes,
            pending_rows=self.pendingRows,
        )
        encoded = "".join({"CAP": "C", "VOLT": "V", "RES": "R"}[mode] for mode in normalized)
        record = self._new_record("row_modes", f"ROWMODES={encoded}", normalized)
        self.pendingRowModes = normalized
        self.rowModeRequestId = None
        self.rowModeTransitionState = "requested"
        self.rowModeError = ""
        self.rowModePendingSince = self._monotonic()
        self._send(record, sender)
        return record

    def request_rail(
        self,
        avdd_uv: int,
        avss_uv: int,
        sender: Callable[[str], None],
        desired_mode: str | None = None,
        desired_row_modes: Any = None,
    ) -> CommandRecord:
        if desired_mode and desired_row_modes is not None:
            raise ValueError("Specify at most one post-rail transition target")
        if int(avdd_uv) <= 0 or int(avss_uv) >= 0:
            raise ValueError("RAILCFG requires positive AVDD and negative AVSS in integer microvolts")
        rail_span_uv = int(avdd_uv) - int(avss_uv)
        if not 3_500_000 <= rail_span_uv <= 6_000_000:
            raise ValueError("RAILCFG AVDD-AVSS span must be between 3.5 V and 6.0 V")
        if desired_mode is not None or desired_row_modes is not None:
            self.arbiter.ensure_single_writer(
                "rail",
                pending_mode=self.pendingMode,
                pending_row_modes=self.pendingRowModes,
                pending_rows=self.pendingRows,
            )
        requested = {"avddUv": int(avdd_uv), "avssUv": int(avss_uv)}
        record = self._new_record("rail", f"RAILCFG={int(avdd_uv)},{int(avss_uv)}", requested)
        self.railConfigured = False
        self.railState = "requested"
        self.railRequestId = None
        self.measuredAvddV = int(avdd_uv) / 1_000_000.0
        self.measuredAvssV = int(avss_uv) / 1_000_000.0
        self.desiredModeAfterRail = _normalize_mode(desired_mode) if desired_mode else None
        self.desiredRowModesAfterRail = (
            _normalize_row_modes(desired_row_modes) if desired_row_modes is not None else None
        )
        if self.desiredModeAfterRail:
            self.pendingMode = self.desiredModeAfterRail
            self.transitionState = "configuring_rail"
            self.modeError = ""
        if self.desiredRowModesAfterRail is not None:
            self.pendingRowModes = self.desiredRowModesAfterRail
            self.rowModeTransitionState = "configuring_rail"
            self.rowModeError = ""
        self._send(record, sender)
        return record

    def observe_rail_telemetry(self, event: RailTelemetry) -> None:
        if (
            self.bootId is not None
            and event.bootId is not None
            and int(event.bootId) != int(self.bootId)
        ):
            return
        if event.source == "external" and bool(event.valid):
            self.railConfigured = True
            if self.railState not in {"requested", "accepted"}:
                self.railState = "applied"
            if event.avddUv is not None:
                self.measuredAvddV = int(event.avddUv) / 1_000_000.0
            if event.avssUv is not None:
                self.measuredAvssV = int(event.avssUv) / 1_000_000.0
        elif event.source in {"none", "internal_monitor"} and self.railState not in {"requested", "accepted"}:
            self.railConfigured = False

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

    def apply_config_snapshot(self, event: ConfigurationSnapshotEvent) -> dict[str, Any]:
        """Install authoritative v2 CONFIG snapshot & reconcile pending/unknown records."""

        previous_mode = self.appliedMode
        outcome = self.arbiter.apply_config_snapshot(
            event,
            commands=self._commands,
            current_boot_id=self.bootId,
            current_connection=self.connectionGeneration,
        )
        if not outcome["installed"]:
            self.authoritativeStateKnown = False
            self.resyncRequired = True
            self.syncState = "resync_required"
            return outcome

        authority: FirmwareConfigIdentity = outcome["authority"]
        if authority.bootId is not None:
            if self.bootId is not None and self.bootId != authority.bootId:
                self.previousBootId = self.bootId
            self.bootId = int(authority.bootId)

        self.activeRows = authority.rows
        self.rowsGeneration = authority.rowsGeneration
        self.rowsAppliedRequestId = authority.rowsRequestId
        self.rowsFrameSeq = authority.appliedFrameBoundary
        self.pendingRows = None
        self.rowsRequestId = None

        self.appliedRowModes = authority.profile
        self.rowModeGeneration = authority.profileGeneration
        self.rowModeRequestId = authority.profileRequestId
        self.rowModeFrameSeq = authority.appliedFrameBoundary
        if self.pendingRowModes is not None:
            resolved_rm = self._find_resolved_state("row_modes")
            self.rowModeTransitionState = "resync_confirmed" if resolved_rm != "RESYNC_CONFIRMED_NOT_APPLIED" else "error"
            self.pendingRowModes = None
            self.rowModePendingSince = None
            if resolved_rm == "RESYNC_CONFIRMED_NOT_APPLIED":
                self.rowModeError = f"Firmware profile remained {''.join(m[0] for m in authority.profile)}"
            else:
                self.rowModeError = ""
        else:
            self.rowModeTransitionState = "applied" if self.rowModeTransitionState == "applied" else "resync_confirmed"
            self.rowModeError = ""

        self.deviceState = authority.state
        if authority.mode in {"CAP", "VOLT", "RES"}:
            self.appliedMode = authority.mode
        elif authority.mode == "MIXED":
            # In MIXED mode, keep appliedMode as compatibility summary of row 1 while authority.mode == MIXED
            self.appliedMode = authority.profile[0]
        self.modeGeneration = authority.modeGeneration
        self.modeRequestId = authority.modeRequestId
        self.modeFrameSeq = authority.appliedFrameBoundary
        if self.pendingMode is not None:
            resolved_mode = self._find_resolved_state("mode")
            self.pendingMode = None
            self.modePendingSince = None
            if resolved_mode == "RESYNC_CONFIRMED_NOT_APPLIED":
                self.transitionState = "error"
                self.modeError = f"Firmware mode remained {authority.mode} ({event.modeTerminal.errorHex})"
            else:
                self.transitionState = "resync_confirmed"
                self.modeError = ""
        elif authority.state in {"DEGRADED", "FAULT", "SAFE", "UNINITIALISED"} or authority.mode == "NONE":
            self.transitionState = "error"
            if event.modeTerminal.outcome == "rejected" and event.modeTerminal.errorCode != 0:
                err_code = event.modeTerminal.errorCode
                err_hex = event.modeTerminal.errorHex
            elif event.profileTerminal.outcome == "rejected" and event.profileTerminal.errorCode != 0:
                err_code = event.profileTerminal.errorCode
                err_hex = event.profileTerminal.errorHex
            else:
                err_code = event.stateError
                err_hex = event.stateErrorHex
            err_suffix = f" ({describe_esp_error(err_code)})" if err_code else ""
            self.modeError = f"Device state={authority.state}, mode={authority.mode}, err={err_hex}{err_suffix}"
        else:
            self.transitionState = "applied" if self.transitionState == "applied" else "resync_confirmed"
            self.modeError = ""

        self._syncSeen = {"mode": True, "rows": True, "row_modes": True}
        has_unknown_records = any(
            record.commandType in {"mode", "row_modes", "rows"} and record.state == "OUTCOME_UNKNOWN"
            for record in self._commands.values()
        )
        self.authoritativeStateKnown = True
        self.resyncRequired = False
        self.syncState = "synced" if not has_unknown_records else "synced_with_unknown_history"
        outcome["modeChanged"] = self.appliedMode != previous_mode
        return outcome

    def _find_resolved_state(self, command_type: str) -> str | None:
        for record in reversed(list(self._commands.values())):
            if record.commandType == command_type and record.state in {
                "RESYNC_CONFIRMED_APPLIED",
                "RESYNC_CONFIRMED_NOT_APPLIED",
            }:
                return record.state
        return None

    def handle(self, event: CommandTransactionEvent) -> dict[str, Any]:
        if int(event.sessionGeneration) != self.sessionGeneration:
            return {"modeApplied": False, "railApplied": False, "ignoredOldSession": True}
        command_type = str(event.commandType).lower()
        phase = str(event.phase).lower()

        if phase == "outcome_query_required" or (
            event.identityKnown is False and command_type in {"mode", "row_modes", "rows"}
        ):
            record = self._match_record(command_type, event)
            if record is not None:
                record.firmwareId = event.requestId if event.requestId is not None else record.firmwareId
                record.state = "OUTCOME_UNKNOWN"
                record.outcomeSource = "outcome_query_required"
                record.error = str(event.error or "terminal_too_long; awaiting CONFIG?")
                record.terminalMessage = event.rawText
                record.terminalRawFields = dict(event.rawFields)
            self.resyncRequired = True
            self.syncState = "resync_required"
            if command_type == "mode" and self.pendingMode is not None:
                self.transitionState = "outcome_unknown"
                self.modeError = str(event.error or "terminal_too_long")
            elif command_type == "row_modes" and self.pendingRowModes is not None:
                self.rowModeTransitionState = "outcome_unknown"
                self.rowModeError = str(event.error or "terminal_too_long")
            return {
                "modeApplied": False,
                "rowModesApplied": False,
                "railApplied": False,
                "needsConfigResync": True,
                "reason": event.error or "outcome_query_required",
            }

        rejected = self._validate_mode_or_profile_event(command_type, phase, event)
        if rejected is not None:
            return rejected

        record = self._match_record(command_type, event)
        now = time.time()
        if record is not None:
            record.firmwareId = event.requestId if event.requestId is not None else record.firmwareId
            if event.firmwareSession:
                record.firmwareSession = event.firmwareSession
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
        has_v2_terminal = bool(
            self.currentAuthority is not None
            or event.configRevision is not None
            or event.firmwareSession
        )
        if command_type == "rows":
            self._handle_rows(event)
            if phase == "applied":
                self.invalidate_authority("rows_applied")
                if has_v2_terminal:
                    result["refreshConfigAuthority"] = True
        elif command_type == "mode":
            result["modeApplied"] = self._handle_mode(event)
            if result["modeApplied"]:
                self.invalidate_authority("mode_applied")
                if has_v2_terminal:
                    result["refreshConfigAuthority"] = True
        elif command_type == "row_modes":
            result["rowModesApplied"] = self._handle_row_modes(event)
            if result["rowModesApplied"]:
                self.invalidate_authority("row_modes_applied")
                if has_v2_terminal:
                    result["refreshConfigAuthority"] = True
        elif command_type == "rail":
            result["railApplied"] = self._handle_rail(event)
        elif command_type == "ads_check":
            self._handle_ads_check(event)
        elif command_type == "ads_identity":
            self.adsDiagnostics["identity"] = dict(event.rawFields)
        elif command_type == "device_state" and phase == "snapshot":
            self._handle_state_snapshot(event.rawFields)
        if (
            command_type in {"mode", "row_modes", "rows"}
            and phase in {"error", "failed", "rejected"}
            and has_v2_terminal
            and (
                event.configRevision is not None
                or str(event.state or "").upper() in {"SAFE", "DEGRADED", "FAULT"}
            )
        ):
            self.invalidate_authority(f"{command_type}_{phase}")
            result["refreshConfigAuthority"] = True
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
            self.arbiter.reset_session()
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
            self.railRequestId = None
            self.desiredModeAfterRail = None
            self.desiredRowModesAfterRail = None
            self.expectedRestart = False
            self.expectedRestartRequestId = None
            self.expectedRestartCommandType = None
        self.authoritativeStateKnown = False
        self.resyncRequired = True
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
                self.modePendingSince = None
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
                self.rowModePendingSince = None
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
        authority = self.currentAuthority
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
            "configAuthority": (
                {
                    "known": authority.known,
                    "sessionId": authority.sessionId,
                    "bootId": authority.bootId,
                    "revision": authority.revision,
                    "appliedFrameBoundary": authority.appliedFrameBoundary,
                    "state": authority.state,
                    "mode": authority.mode,
                    "rows": authority.rows,
                    "profile": list(authority.profile),
                    "modeGeneration": authority.modeGeneration,
                    "modeRequestId": authority.modeRequestId,
                    "rowsGeneration": authority.rowsGeneration,
                    "rowsRequestId": authority.rowsRequestId,
                    "profileGeneration": authority.profileGeneration,
                    "profileRequestId": authority.profileRequestId,
                }
                if authority is not None
                else None
            ),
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
