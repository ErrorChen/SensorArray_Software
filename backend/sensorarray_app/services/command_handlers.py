from __future__ import annotations

from typing import Any

from sensorarray_app.domain.models import CommandTransactionEvent
from sensorarray_app.services.command_records import (
    _normalize_mode,
    _normalize_row_modes,
    _optional_int,
    _rejected_transaction_result,
)


class CommandDomainHandlersMixin:
    """Per-domain transaction state machines and pre-mutation validators."""

    def _validate_mode_or_profile_event(
        self,
        command_type: str,
        phase: str,
        event: CommandTransactionEvent,
    ) -> dict[str, Any] | None:
        if phase == "outcome_query_required":
            return None
        if (
            command_type in {"mode", "row_modes"}
            and phase in {"accepted", "applied"}
            and event.requestId is None
        ):
            return {
                "modeApplied": False,
                "rowModesApplied": False,
                "railApplied": False,
                "rejectedMissingRequestId": True,
            }
        if (
            command_type in {"mode", "row_modes"}
            and phase == "applied"
            and (
                event.generation is None
                or event.frameSeq is None
                or int(event.generation) < 0
                or int(event.frameSeq) < 0
            )
        ):
            return {
                "modeApplied": False,
                "rowModesApplied": False,
                "railApplied": False,
                "rejectedMissingBoundary": True,
            }
        if command_type == "mode" and phase in {"accepted", "applied", "failed", "rejected", "error"}:
            event_mode_value = event.appliedValue or event.requestedValue
            if event_mode_value is not None:
                try:
                    event_mode = _normalize_mode(str(event_mode_value))
                except ValueError:
                    return _rejected_transaction_result("rejectedInvalidValue")
                if self.pendingMode is not None and event_mode != self.pendingMode:
                    return _rejected_transaction_result("rejectedMismatchedValue")
            if self.modeRequestId is not None and self.pendingMode is not None and event.requestId != self.modeRequestId:
                if not (phase == "rejected" and event.requestId is None):
                    return _rejected_transaction_result("rejectedMismatchedRequestId")
        if command_type == "row_modes" and phase in {"accepted", "applied", "failed", "rejected", "error"}:
            event_profile_value = event.appliedValue or event.requestedValue
            if event_profile_value is not None:
                try:
                    event_profile = _normalize_row_modes(event_profile_value)
                except ValueError:
                    return _rejected_transaction_result("rejectedInvalidValue")
                if self.pendingRowModes is not None and event_profile != self.pendingRowModes:
                    return _rejected_transaction_result("rejectedMismatchedValue")
            if (
                self.rowModeRequestId is not None
                and self.pendingRowModes is not None
                and event.requestId != self.rowModeRequestId
            ):
                if not (phase == "rejected" and event.requestId is None):
                    return _rejected_transaction_result("rejectedMismatchedRequestId")
        return None

    def _handle_state_snapshot(self, fields: dict[str, str]) -> None:
        active = fields.get("active")
        normalized_active = str(active or "").strip().upper()
        if normalized_active in {"CAP", "VOLT", "RES"}:
            self.resync_authoritative(
                mode=normalized_active,
                mode_generation=_optional_int(fields.get("gen")),
                mode_request_id=_optional_int(fields.get("rid")),
            )
            return
        if normalized_active:
            if self.pendingMode is not None:
                self._resolve_unknown_records("mode", False)
                self.pendingMode = None
                self.modePendingSince = None
            state = str(fields.get("state") or normalized_active).strip().upper()
            self.deviceState = state
            self.authoritativeStateKnown = False
            self.syncState = "device_degraded"
            self.resyncRequired = True
            self.transitionState = "error"
            self.modeError = f"Device reported state={state}, active={normalized_active}"

    def observe_mode_frame(self, mode: str, generation: int | None, request_id: int | None, seq: int) -> bool:
        normalized = _normalize_mode(mode)
        if self.pendingMode is not None:
            return False
        changed = normalized != self.appliedMode
        if changed or self.modeGeneration is None:
            self.appliedMode = normalized
            self.modeGeneration = generation
            self.modeRequestId = request_id
            self.modeFrameSeq = int(seq)
            self.transitionState = "synced" if changed else "applied"
            self.modeError = ""
            self.modePendingSince = None
        return changed

    def observe_row_modes_frame(
        self,
        modes: Any,
        generation: int | None,
        request_id: int | None,
        seq: int,
    ) -> bool:
        """Synchronise a first-attach profile without bypassing RMAPP."""

        normalized = _normalize_row_modes(modes)
        if self.pendingRowModes is not None:
            return False
        changed = normalized != self.appliedRowModes
        if changed or self.rowModeGeneration is None:
            self.appliedRowModes = normalized
            self.rowModeGeneration = generation
            self.rowModeRequestId = request_id
            self.rowModeFrameSeq = int(seq)
            self.rowModeTransitionState = "synced" if changed else "applied"
            self.rowModeError = ""
            self.rowModePendingSince = None
        return changed

    def _handle_rows(self, event: CommandTransactionEvent) -> None:
        if event.phase == "accepted":
            if self.rowsRequestId is not None and event.requestId != self.rowsRequestId:
                return
            if event.requestedValue is not None:
                self.requestedRows = int(event.requestedValue)
                self.pendingRows = int(event.requestedValue)
                self.rowsRequestId = event.requestId
        elif event.phase == "applied" and event.appliedValue is not None:
            if self.rowsRequestId is None or event.requestId != self.rowsRequestId:
                return
            self.activeRows = int(event.appliedValue)
            self.rowsGeneration = event.generation
            self.rowsAppliedRequestId = event.requestId
            self.rowsFrameSeq = event.frameSeq
            self.pendingRows = None
            self.rowsRequestId = None
        elif event.phase in {"error", "failed", "rejected"}:
            if self.rowsRequestId is None:
                matches_error = event.requestId is None
            else:
                matches_error = event.requestId in {None, self.rowsRequestId}
            if matches_error:
                self.pendingRows = None
                self.rowsRequestId = None
                if event.error:
                    self.protocolWarnings.append(f"ROWS rejected: {event.error}")
        elif event.phase == "snapshot" and event.appliedValue is not None:
            self.resync_authoritative(rows=int(event.appliedValue))
            self.rowsGeneration = event.generation
            self.rowsAppliedRequestId = event.requestId
            self.rowsFrameSeq = event.frameSeq

    def _handle_mode(self, event: CommandTransactionEvent) -> bool:
        if event.phase == "accepted":
            requested = _normalize_mode(str(event.requestedValue))
            if self.pendingMode is not None and requested != self.pendingMode:
                return False
            if self.modeRequestId is not None and self.pendingMode is not None and event.requestId != self.modeRequestId:
                return False
            if self.pendingMode is None and self.modeRequestId is not None:
                old_mode = _normalize_mode(str(event.oldValue)) if event.oldValue is not None else None
                if event.requestId == self.modeRequestId or old_mode != self.appliedMode:
                    return False
            self.pendingMode = requested
            self.modeRequestId = event.requestId
            self.transitionState = "accepted"
            self.modeError = ""
            self.modePendingSince = self._monotonic()
            return False
        if event.phase == "applied":
            applied = _normalize_mode(str(event.appliedValue or event.requestedValue))
            if self.pendingMode != applied or self.modeRequestId != event.requestId:
                return False
            self.appliedMode = applied
            self.pendingMode = None
            self.transitionState = "applied"
            self.modeGeneration = event.generation
            self.modeFrameSeq = event.frameSeq
            self.modeError = ""
            self.modePendingSince = None
            self.deviceState = {"CAP": "CAPACITANCE", "VOLT": "VOLTAGE", "RES": "RESISTANCE"}[applied]
            self.appliedRowModes = (applied,) * 8
            if self.pendingRowModes is None:
                self.rowModeRequestId = event.requestId
                self.rowModeGeneration = None
                self.rowModeFrameSeq = event.frameSeq
                self.rowModeTransitionState = "applied"
                self.rowModeError = ""
                self.rowModePendingSince = None
            return True
        if event.phase in {"error", "failed", "rejected"}:
            if self.modeRequestId is None:
                matches_error = event.requestId is None
            else:
                matches_error = event.requestId in {None, self.modeRequestId}
            if matches_error:
                self.transitionState = "error"
                self.pendingMode = None
                self.modePendingSince = None
                device_state = str(event.state or "").upper()
                detail = str(event.error or event.state or "mode transition failed")
                if device_state in {"SAFE", "DEGRADED", "FAULT"}:
                    self.deviceState = device_state
                    self.modeError = f"Firmware entered {device_state}: {detail}"
                else:
                    self.modeError = detail
            return False
        return False

    def _handle_row_modes(self, event: CommandTransactionEvent) -> bool:
        phase = str(event.phase).lower()
        if phase == "snapshot" and event.appliedValue is not None:
            self.resync_authoritative(
                row_modes=event.appliedValue,
                profile_generation=event.generation,
                profile_request_id=event.requestId,
            )
            return False
        if phase == "accepted":
            requested = _normalize_row_modes(event.requestedValue)
            if self.pendingRowModes is not None and requested != self.pendingRowModes:
                return False
            if self.rowModeRequestId is not None and self.pendingRowModes is not None and event.requestId != self.rowModeRequestId:
                return False
            if self.pendingRowModes is None and self.rowModeRequestId is not None:
                old_modes = _normalize_row_modes(event.oldValue) if event.oldValue is not None else None
                if event.requestId == self.rowModeRequestId or old_modes != self.appliedRowModes:
                    return False
            self.pendingRowModes = requested
            self.rowModeRequestId = event.requestId
            self.rowModeTransitionState = "accepted"
            self.rowModeError = ""
            self.rowModePendingSince = self._monotonic()
            return False
        if phase == "applied":
            applied = _normalize_row_modes(event.appliedValue or event.requestedValue)
            if self.pendingRowModes != applied or self.rowModeRequestId != event.requestId:
                return False
            self.appliedRowModes = applied
            self.pendingRowModes = None
            self.rowModeTransitionState = "applied"
            self.rowModeGeneration = event.generation
            self.rowModeFrameSeq = event.frameSeq
            self.rowModeError = ""
            self.rowModePendingSince = None
            if len(set(applied)) == 1:
                self.appliedMode = applied[0]
                self.modeGeneration = None
                self.modeRequestId = event.requestId
                self.modeFrameSeq = event.frameSeq
                self.transitionState = "applied_by_row_profile"
                self.deviceState = {
                    "CAP": "CAPACITANCE",
                    "VOLT": "VOLTAGE",
                    "RES": "RESISTANCE",
                }[applied[0]]
            return True
        if phase in {"error", "failed", "rejected"}:
            if self.rowModeRequestId is None:
                matches_error = event.requestId is None
            else:
                matches_error = event.requestId in {None, self.rowModeRequestId}
            if matches_error:
                self.rowModeTransitionState = "error"
                self.pendingRowModes = None
                self.rowModePendingSince = None
                self.rowModeError = str(event.error or event.state or "row mode transition failed")
            return False
        return False

    def _handle_rail(self, event: CommandTransactionEvent) -> bool:
        if event.phase == "accepted":
            if self.railRequestId is not None and event.requestId != self.railRequestId:
                return False
            self.railState = "accepted"
            self.railRequestId = event.requestId
            return False
        if event.phase == "applied":
            if self.railRequestId != event.requestId:
                return False
            self.railConfigured = True
            self.railState = "applied"
            fields = event.rawFields
            if "avdd" in fields:
                self.measuredAvddV = int(fields["avdd"], 0) / 1_000_000.0
            if "avss" in fields:
                self.measuredAvssV = int(fields["avss"], 0) / 1_000_000.0
            return True
        if event.phase in {"error", "failed", "rejected"}:
            if self.railRequestId is not None and event.requestId not in {None, self.railRequestId}:
                return False
            self.railConfigured = False
            self.railState = "error"
            if self.desiredModeAfterRail:
                self.transitionState = "error"
                self.modeError = str(event.error or "rail configuration failed")
                self.pendingMode = None
                self.desiredModeAfterRail = None
            if self.desiredRowModesAfterRail is not None:
                self.rowModeTransitionState = "error"
                self.rowModeError = str(event.error or "rail configuration failed")
                self.pendingRowModes = None
                self.desiredRowModesAfterRail = None
            return False
        return False

    def _handle_ads_check(self, event: CommandTransactionEvent) -> None:
        if event.phase == "accepted":
            active_request_id = self.adsDiagnostics.get("requestId")
            if (
                active_request_id is not None
                and event.requestId != active_request_id
                and self.adsDiagnostics.get("state") == "checking"
            ):
                return
            self.adsDiagnostics["requestId"] = event.requestId
            self.adsDiagnostics["state"] = "checking"
            self.adsDiagnostics["error"] = ""
            return
        active_request_id = self.adsDiagnostics.get("requestId")
        if active_request_id is not None and event.requestId != active_request_id:
            return
        self.adsDiagnostics["requestId"] = event.requestId
        if event.phase in {"checking", "progress"}:
            self.adsDiagnostics["state"] = "checking"
            self.adsDiagnostics["check"] = dict(event.rawFields)
        elif event.phase in {"complete", "completed", "applied"}:
            self.adsDiagnostics["statistics"] = dict(event.rawFields)
            restore = str(event.rawFields.get("restore", "")).lower()
            self.adsDiagnostics["state"] = "completed" if restore in {"", "ok"} else "failed"
            if restore not in {"", "ok"}:
                self.adsDiagnostics["error"] = f"ADS restore result: {restore}"
        elif event.phase in {"error", "failed", "rejected"}:
            self.adsDiagnostics["state"] = "failed"
            self.adsDiagnostics["error"] = str(event.error or event.state or "ADS check failed")
