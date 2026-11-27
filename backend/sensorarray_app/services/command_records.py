from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from typing import Any, Callable

from sensorarray_app.domain.models import CommandTransactionEvent
from sensorarray_app.transport.base import TransportNotSent, TransportWriteOutcomeUnknown


@dataclass
class CommandRecord:
    localId: int
    commandType: str
    command: str
    requestedValue: Any
    state: str
    sentTime: float
    firmwareId: int | None = None
    acceptedTime: float | None = None
    appliedTime: float | None = None
    appliedValue: Any = None
    generation: int | None = None
    frameSeq: int | None = None
    error: str = ""
    message: str = ""
    rawFields: dict[str, str] = field(default_factory=dict)
    acceptedMessage: str = ""
    acceptedRawFields: dict[str, str] = field(default_factory=dict)
    terminalMessage: str = ""
    terminalRawFields: dict[str, str] = field(default_factory=dict)
    timeoutObserved: bool = False
    outcomeSource: str = "wire"
    bootId: int | None = None
    terminalCount: int = 0
    sentMonotonic: float = field(default_factory=time.monotonic)
    firmwareSession: str = ""
    acceptedConnection: int = 0
    reconciliationConnection: int | None = None

    @property
    def requestedRows(self) -> int | None:
        return int(self.requestedValue) if self.commandType == "rows" and self.requestedValue is not None else None


class CommandLedgerMixin:
    """Audit ledger, wire dispatch, record matching, and monotonic timeout mechanics."""

    def _mark_inflight_outcome_unknown(self) -> None:
        for record in self._commands.values():
            if record.state in {"REQUESTED", "ACCEPTED"}:
                record.state = "OUTCOME_UNKNOWN"
                record.error = "Connection changed before a terminal firmware event; resync required"

    def observe_action_state(self, command_type: str, applied_value: Any) -> bool:
        """Complete an id-less setter whose authoritative reply is a state record."""

        for record in reversed(list(self._commands.values())):
            if record.commandType != command_type or record.state not in {"REQUESTED", "OUTCOME_UNKNOWN"}:
                continue
            if not _values_match(record.requestedValue, applied_value):
                continue
            record.state = "APPLIED"
            record.appliedValue = applied_value
            record.appliedTime = time.time()
            record.outcomeSource = "state_readback"
            record.error = ""
            record.terminalCount += 1
            return True
        return False

    def _resolve_unknown_records(self, command_type: str, applied: bool) -> None:
        for record in reversed(list(self._commands.values())):
            if record.commandType != command_type or record.state not in {"REQUESTED", "ACCEPTED", "OUTCOME_UNKNOWN"}:
                continue
            record.state = "RESYNC_CONFIRMED_APPLIED" if applied else "RESYNC_CONFIRMED_NOT_APPLIED"
            record.appliedTime = time.time()
            record.outcomeSource = "state_resync"
            record.reconciliationConnection = self.connectionGeneration
            return

    def cancel_pending_wait(self, reason: str = "cancelled") -> None:
        """Release transient local pending state safely on disconnect/stop without fabricating outcomes."""

        for record in self._commands.values():
            if record.state in {"REQUESTED", "ACCEPTED"}:
                record.state = "OUTCOME_UNKNOWN"
                record.error = reason
        if self.pendingMode is not None:
            self.transitionState = "outcome_unknown"
            self.modeError = reason
            self.modePendingSince = None
        if self.pendingRowModes is not None:
            self.rowModeTransitionState = "outcome_unknown"
            self.rowModeError = reason
            self.rowModePendingSince = None
        if self.pendingRows is not None:
            self.protocolWarnings.append(f"ROWS wait interrupted: {reason}")
        self.resyncRequired = True
        if self.syncState == "synced":
            self.syncState = "resync_required"

    def timeout_old(self, seconds: float = 5.0) -> bool:
        now_mono = time.monotonic()
        newly_timed_out = False
        for record in self._commands.values():
            if record.state not in {"REQUESTED", "ACCEPTED"} or now_mono - record.sentMonotonic <= seconds:
                continue
            newly_timed_out = True
            record.state = "OUTCOME_UNKNOWN"
            record.timeoutObserved = True
            record.error = "Timed out observing a terminal event; firmware outcome is unknown"
            if record.commandType == "mode" and self.pendingMode == record.requestedValue:
                self.transitionState = "outcome_unknown"
                self.modeError = record.error
            if record.commandType == "row_modes" and self.pendingRowModes == record.requestedValue:
                self.rowModeTransitionState = "outcome_unknown"
                self.rowModeError = "Timed out observing RMAPP/RMERR; firmware outcome is unknown"
            if record.commandType == "rail" and self.railState in {"requested", "accepted"}:
                self.railState = "outcome_unknown"
                if self.desiredModeAfterRail:
                    self.transitionState = "outcome_unknown"
                    self.modeError = "Timed out observing RAPP; firmware outcome is unknown"
                if self.desiredRowModesAfterRail is not None:
                    self.rowModeTransitionState = "outcome_unknown"
                    self.rowModeError = "Timed out observing RAPP; firmware outcome is unknown"
        if (
            self.pendingMode is not None
            and self.modePendingSince is not None
            and self.transitionState in {"requested", "accepted"}
            and now_mono - self.modePendingSince > seconds
        ):
            newly_timed_out = True
            self.transitionState = "outcome_unknown"
            self.modeError = "Timed out observing MAPP/MERR; firmware outcome is unknown"
        if (
            self.pendingRowModes is not None
            and self.rowModePendingSince is not None
            and self.rowModeTransitionState in {"requested", "accepted"}
            and now_mono - self.rowModePendingSince > seconds
        ):
            newly_timed_out = True
            self.rowModeTransitionState = "outcome_unknown"
            self.rowModeError = "Timed out observing RMAPP/RMERR; firmware outcome is unknown"
        if newly_timed_out:
            self.resyncRequired = True
            self.syncState = "resync_required"
        return newly_timed_out

    def _new_record(self, command_type: str, command: str, requested_value: Any) -> CommandRecord:
        local_id = next(self._ids)
        current_session = (
            self.arbiter.state.currentAuthority.sessionId
            if getattr(self, "arbiter", None) and self.arbiter.state.currentAuthority is not None
            else ""
        )
        record = CommandRecord(
            localId=local_id,
            commandType=command_type,
            command=command,
            requestedValue=requested_value,
            state="REQUESTED",
            sentTime=time.time(),
            sentMonotonic=time.monotonic(),
            bootId=self.bootId,
            firmwareSession=current_session,
            acceptedConnection=self.connectionGeneration,
        )
        self._commands[local_id] = record
        return record

    def _send(self, record: CommandRecord, sender: Callable[[str], None]) -> None:
        try:
            sender(record.command)
        except TransportWriteOutcomeUnknown as exc:
            record.state = "OUTCOME_UNKNOWN"
            record.error = str(exc)
            record.outcomeSource = "ambiguous_write"
            self.resyncRequired = True
            self.syncState = "resync_required"
            if record.commandType == "mode":
                self.transitionState = "outcome_unknown"
                self.modeError = str(exc)
            elif record.commandType == "row_modes":
                self.rowModeTransitionState = "outcome_unknown"
                self.rowModeError = str(exc)
            elif record.commandType == "rail":
                self.railState = "outcome_unknown"
            raise
        except TransportNotSent as exc:
            self._mark_not_sent(record, exc)
            raise
        except Exception as exc:
            self._mark_not_sent(record, exc)
            raise

    def _mark_not_sent(self, record: CommandRecord, exc: Exception) -> None:
        record.state = "NOT_SENT"
        record.error = str(exc)
        record.outcomeSource = "host_pre_submit"
        if record.commandType == "mode":
            self.transitionState = "not_sent"
            self.modeError = str(exc)
            self.pendingMode = None
            self.modePendingSince = None
        if record.commandType == "row_modes":
            self.rowModeTransitionState = "not_sent"
            self.rowModeError = str(exc)
            self.pendingRowModes = None
            self.rowModePendingSince = None
        if record.commandType == "rail":
            self.railState = "not_sent"
            if self.desiredModeAfterRail:
                self.transitionState = "error"
                self.modeError = str(exc)
                self.pendingMode = None
                self.modePendingSince = None
                self.desiredModeAfterRail = None
        if record.commandType == "rows":
            self.pendingRows = None
            self.rowsRequestId = None

    def _match_record(self, command_type: str, event: CommandTransactionEvent) -> CommandRecord | None:
        if event.requestId is not None:
            for record in reversed(list(self._commands.values())):
                if record.commandType == command_type and record.firmwareId == event.requestId:
                    if record.firmwareSession and event.firmwareSession and record.firmwareSession != event.firmwareSession:
                        continue
                    return record
            if str(event.phase).lower() != "accepted":
                if str(event.phase).lower() not in {"rejected", "failed", "error", "outcome_query_required"}:
                    return None
        for record in reversed(list(self._commands.values())):
            if record.commandType != command_type or record.state not in {"REQUESTED", "ACCEPTED", "OUTCOME_UNKNOWN"}:
                continue
            if record.firmwareSession and event.firmwareSession and record.firmwareSession != event.firmwareSession:
                continue
            if event.requestId is not None and record.firmwareId is not None and record.firmwareId != event.requestId:
                continue
            if event.requestedValue is None or _values_match(record.requestedValue, event.requestedValue):
                return record
        return None


def _normalize_mode(mode: str) -> str:
    normalized = str(mode).strip().upper()
    normalized = {"CAPACITANCE": "CAP", "VOLTAGE": "VOLT", "RESISTANCE": "RES"}.get(normalized, normalized)
    if normalized not in {"CAP", "VOLT", "RES"}:
        raise ValueError("measurement mode must be CAP, VOLT, or RES")
    return normalized


def _normalize_row_modes(modes: Any) -> tuple[str, ...]:
    if isinstance(modes, str):
        compact = modes.strip().upper()
        if len(compact) == 8 and set(compact) <= {"C", "V", "R"}:
            modes = tuple({"C": "CAP", "V": "VOLT", "R": "RES"}[item] for item in compact)
        else:
            raise ValueError("row modes must contain exactly 8 CAP, VOLT, or RES entries")
    try:
        normalized = tuple(_normalize_mode(str(mode)) for mode in modes)
    except TypeError as exc:
        raise ValueError("row modes must contain exactly 8 CAP, VOLT, or RES entries") from exc
    if len(normalized) != 8:
        raise ValueError("row modes must contain exactly 8 CAP, VOLT, or RES entries")
    return normalized


def _values_match(left: Any, right: Any) -> bool:
    if isinstance(left, str) and isinstance(right, str):
        return left.upper() == right.upper()
    if isinstance(left, dict) and isinstance(right, dict):
        shared_keys = set(left).intersection(right)
        return bool(shared_keys) and all(_values_match(left[key], right[key]) for key in shared_keys)
    return left == right


def _record_payload(record: CommandRecord) -> dict[str, Any]:
    payload = asdict(record)
    payload["requestedRows"] = record.requestedRows
    return payload


def _optional_int(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(str(value), 0)
    except (TypeError, ValueError):
        return None


def _rejected_transaction_result(reason: str) -> dict[str, Any]:
    return {
        "modeApplied": False,
        "rowModesApplied": False,
        "railApplied": False,
        reason: True,
    }
