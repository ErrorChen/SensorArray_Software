from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from sensorarray_app.domain.config_identity import (
    ConfigurationSnapshotEvent,
    DomainTerminalStatus,
    FirmwareConfigIdentity,
    u32_compare,
)


@dataclass
class ConfigArbiterState:
    currentAuthority: FirmwareConfigIdentity | None = None
    stateError: int = 0
    stateErrorHex: str = "0x0"
    modeTerminal: DomainTerminalStatus | None = None
    profileTerminal: DomainTerminalStatus | None = None
    rowsTerminal: DomainTerminalStatus | None = None
    lastSnapshotTime: float | None = None
    lastSnapshotConnection: int = 0
    unresolvedReason: str = ""
    sessionHistory: list[str] = field(default_factory=list)


class ConfigArbiter:
    """Single-writer configuration arbiter & v2 CONFIG authority reconciler."""

    def __init__(self) -> None:
        self.state = ConfigArbiterState()

    def reset_for_connection(self) -> None:
        self.state.unresolvedReason = "WAITING_FOR_CONFIG_SNAPSHOT"

    def reset_session(self) -> None:
        self.state = ConfigArbiterState(unresolvedReason="WAITING_FOR_CONFIG_SNAPSHOT")

    def ensure_single_writer(
        self,
        command_type: str,
        *,
        pending_mode: str | None,
        pending_row_modes: tuple[str, ...] | None,
        pending_rows: int | None,
    ) -> None:
        if pending_mode is not None:
            raise RuntimeError("a measurement mode transaction is already pending")
        if pending_row_modes is not None:
            raise RuntimeError("a row-mode profile transaction is already pending")
        if pending_rows is not None:
            raise RuntimeError("a rows geometry transaction is already pending")

    def apply_config_snapshot(
        self,
        event: ConfigurationSnapshotEvent,
        *,
        commands: dict[int, Any],
        current_boot_id: int | None,
        current_connection: int,
    ) -> dict[str, Any]:
        identity = event.identity
        previous = self.state.currentAuthority
        previous_boot = current_boot_id if current_boot_id is not None else (previous.bootId if previous else None)

        if not identity.sessionId or identity.revision == 0:
            self.state.unresolvedReason = "CONFIG_IDENTITY_UNPUBLISHED"
            return {
                "installed": False,
                "needsResync": True,
                "reason": "rev=0",
                "sessionChanged": False,
                "bootChanged": False,
                "revChanged": False,
                "resolvedRecordIds": [],
                "abortedRecordIds": [],
            }

        session_changed = previous is not None and previous.sessionId != identity.sessionId
        boot_changed = previous_boot is not None and identity.bootId is not None and previous_boot != identity.bootId
        rev_changed = (
            previous is None
            or session_changed
            or previous.revision != identity.revision
        )
        # Never short-circuit on rev == previous.revision: terminals must still be reconciled.
        self.state.currentAuthority = identity
        self.state.stateError = event.stateError
        self.state.stateErrorHex = event.stateErrorHex
        self.state.modeTerminal = event.modeTerminal
        self.state.profileTerminal = event.profileTerminal
        self.state.rowsTerminal = event.rowsTerminal
        self.state.lastSnapshotTime = time.time()
        self.state.lastSnapshotConnection = int(current_connection)
        self.state.unresolvedReason = ""
        if identity.sessionId not in self.state.sessionHistory:
            self.state.sessionHistory = [*self.state.sessionHistory[-15:], identity.sessionId]

        resolved_ids: list[int] = []
        aborted_ids: list[int] = []
        now = time.time()

        terminal_map = {
            "mode": (event.modeTerminal, identity.modeRequestId),
            "row_modes": (event.profileTerminal, identity.profileRequestId),
            "rows": (event.rowsTerminal, identity.rowsRequestId),
        }

        for record in reversed(list(commands.values())):
            if record.commandType not in terminal_map:
                continue
            if record.state not in {"REQUESTED", "ACCEPTED", "OUTCOME_UNKNOWN", "EXPECTED_RESTART"}:
                continue
            if not _record_eligible_for_session(record, identity, previous_boot, session_changed or boot_changed):
                record.state = "ABORTED_BY_REBOOT"
                record.error = f"Firmware session/boot changed before terminal confirmation (session={identity.sessionId})"
                aborted_ids.append(record.localId)
                continue
            if record.firmwareId is None:
                # Without a firmware requestId we never guess from mode/rows equality.
                continue
            terminal, applied_rid = terminal_map[record.commandType]
            if terminal.terminalId == record.firmwareId:
                if terminal.outcome == "applied":
                    record.state = "RESYNC_CONFIRMED_APPLIED"
                    record.appliedTime = now
                    record.appliedValue = _applied_value_for(record.commandType, identity)
                    record.outcomeSource = "config_terminal"
                    record.error = ""
                    record.reconciliationConnection = int(current_connection)
                    record.firmwareSession = identity.sessionId
                    resolved_ids.append(record.localId)
                elif terminal.outcome == "rejected":
                    record.state = "RESYNC_CONFIRMED_NOT_APPLIED"
                    record.appliedTime = now
                    record.outcomeSource = "config_terminal"
                    record.error = f"Firmware rejected during CONFIG reconciliation ({terminal.errorHex})"
                    record.reconciliationConnection = int(current_connection)
                    record.firmwareSession = identity.sessionId
                    resolved_ids.append(record.localId)
                else:
                    # mterm=none while firmwareId matches terminalId should not happen,
                    # fall back to checking applied_rid; otherwise keep unknown.
                    if applied_rid == record.firmwareId:
                        record.state = "RESYNC_CONFIRMED_APPLIED"
                        record.appliedTime = now
                        record.appliedValue = _applied_value_for(record.commandType, identity)
                        record.outcomeSource = "config_applied_id"
                        record.error = ""
                        record.reconciliationConnection = int(current_connection)
                        record.firmwareSession = identity.sessionId
                        resolved_ids.append(record.localId)
            elif applied_rid is not None and applied_rid == record.firmwareId:
                record.state = "RESYNC_CONFIRMED_APPLIED"
                record.appliedTime = now
                record.appliedValue = _applied_value_for(record.commandType, identity)
                record.outcomeSource = "config_applied_id"
                record.error = ""
                record.reconciliationConnection = int(current_connection)
                record.firmwareSession = identity.sessionId
                resolved_ids.append(record.localId)
            elif (
                terminal.outcome != "none"
                and _newer_u32(terminal.terminalId, record.firmwareId)
                and record.state == "OUTCOME_UNKNOWN"
            ):
                # Terminal already moved past this requestId and it is not applied_rid;
                # preserve OUTCOME_UNKNOWN unless applied_rid equals it.
                continue

        return {
            "installed": True,
            "needsResync": False,
            "sessionChanged": session_changed,
            "bootChanged": boot_changed,
            "revChanged": rev_changed,
            "resolvedRecordIds": resolved_ids,
            "abortedRecordIds": aborted_ids,
            "authority": identity,
        }


def _record_eligible_for_session(
    record: Any,
    identity: FirmwareConfigIdentity,
    previous_boot: int | None,
    reset_detected: bool,
) -> bool:
    if getattr(record, "firmwareSession", ""):
        return record.firmwareSession == identity.sessionId
    if getattr(record, "bootId", None) is not None and identity.bootId is not None:
        return int(record.bootId) == int(identity.bootId)
    if reset_detected:
        return False
    if previous_boot is not None and identity.bootId is not None and int(previous_boot) != int(identity.bootId):
        return False
    return True


def _applied_value_for(command_type: str, identity: FirmwareConfigIdentity) -> Any:
    if command_type == "mode":
        return identity.mode
    if command_type == "rows":
        return identity.rows
    if command_type == "row_modes":
        return identity.profile
    return None


def _newer_u32(left: int, right: int) -> bool:
    cmp = u32_compare(left, right)
    return cmp is not None and cmp > 0


__all__ = ["ConfigArbiter", "ConfigArbiterState"]
