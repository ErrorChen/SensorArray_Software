from __future__ import annotations

from typing import Any

from sensorarray_app.domain.config_identity import normalize_firmware_session_id
from sensorarray_app.domain.models import (
    CommandAccepted,
    CommandApplied,
    CommandTransactionEvent,
    RecoveryEvent,
    RestartEvent,
    TransportEnvelope,
)
from sensorarray_app.protocol.log_status_events import (
    _ads_check_event,
    _ads_check_statistics_event,
    _ads_failure_detail,
    _ads_identity_event,
)
from sensorarray_app.protocol.log_tags_and_fields import (
    _error_is_zero,
    _int,
    _optional_bool,
    _optional_int,
    _row_profile,
    _transaction_error,
)


def decode_command_transaction_events(
    tag: str,
    fields: dict[str, str],
    envelope: TransportEnvelope,
    line: str,
) -> list[Any]:
    events: list[Any] = []
    if tag in {"RCMD", "RAPP", "RACK", "RERR"}:
        _decode_rows_or_deferred_tx(tag, fields, envelope, line, events)
    elif tag in {"MACK", "MAPP", "MERR", "RMACK", "RMAPP", "RMERR"}:
        _decode_mode_or_profile_tx(tag, fields, envelope, line, events)
    else:
        _decode_action_or_snapshot_tx(tag, fields, envelope, line, events)
    return events


def _is_overflow_terminal(fields: dict[str, str]) -> bool:
    state = (fields.get("state") or "").strip().lower()
    reason = (fields.get("reason") or "").strip().lower()
    return state == "outcome_query_required" or reason == "terminal_too_long"


def _rerr_command_type(fields: dict[str, str]) -> str:
    deferred = (fields.get("cmd") or "").strip().upper()
    if deferred in {"RECOVER", "RESTART", "ROWS"}:
        return deferred.lower()
    reason = (fields.get("reason") or "").strip().lower()
    if _is_overflow_terminal(fields) or "rows" in fields or reason in {"invalid_rows", "unchanged"}:
        return "rows"
    return "rail"


def _decode_rows_or_deferred_tx(
    tag: str,
    fields: dict[str, str],
    envelope: TransportEnvelope,
    line: str,
    events: list[Any],
) -> None:
    if tag == "RCMD":
        events.append(
            CommandAccepted(
                commandId=_int(fields.get("id"), -1),
                oldRows=_optional_int(fields.get("old")),
                requestedRows=_optional_int(fields.get("req")),
                generation=_optional_int(fields.get("generation") or fields.get("gen")),
                sessionGeneration=envelope.sessionGeneration,
                rawText=line,
            )
        )
        events.append(
            _transaction(
                "rows",
                "accepted",
                fields,
                envelope,
                line,
                oldValue=_optional_int(fields.get("old")),
                requestedValue=_optional_int(fields.get("req")),
            )
        )
    elif tag == "RAPP":
        deferredCommand = (fields.get("cmd") or "").strip().upper()
        if deferredCommand in {"RESTART", "RECOVER"}:
            commandType = deferredCommand.lower()
            deferredState = (fields.get("state") or "unknown").strip().lower()
            phase = (
                "restarting"
                if deferredState == "restarting"
                else "complete"
                if deferredState in {"applied", "safe", "complete", "completed"}
                else "failed"
            )
            events.append(
                _transaction(
                    commandType,
                    phase,
                    fields,
                    envelope,
                    line,
                    appliedValue={"level": _optional_int(fields.get("level")), "kind": fields.get("kind")},
                    error=_transaction_error(fields) if phase == "failed" else None,
                )
            )
            if deferredCommand == "RECOVER":
                events.append(
                    RecoveryEvent(
                        kind=deferredState,
                        expected=deferredState == "restarting",
                        resetReason=fields.get("reason", "unknown"),
                        details=dict(fields),
                    )
                )
            if deferredCommand == "RESTART" or deferredState == "restarting":
                events.append(
                    RestartEvent(
                        phase=phase,
                        requestId=_optional_int(fields.get("id")),
                        kind=fields.get("kind") or ("manual" if deferredCommand == "RESTART" else "auto"),
                        rawFields=dict(fields),
                    )
                )
        elif _is_rail_response(fields):
            railValue = _rail_value(fields)
            events.append(
                _transaction(
                    "rail",
                    "applied",
                    fields,
                    envelope,
                    line,
                    requestedValue=railValue,
                    appliedValue=railValue,
                )
            )
        else:
            events.append(
                CommandApplied(
                    commandId=_int(fields.get("id"), -1),
                    seq=_optional_int(fields.get("seq")),
                    oldRows=_optional_int(fields.get("old")),
                    newRows=_optional_int(fields.get("new")),
                    generation=_optional_int(fields.get("gen") or fields.get("generation")),
                    sessionGeneration=envelope.sessionGeneration,
                    rawText=line,
                )
            )
            events.append(
                _transaction(
                    "rows",
                    "applied",
                    fields,
                    envelope,
                    line,
                    oldValue=_optional_int(fields.get("old")),
                    appliedValue=_optional_int(fields.get("new")),
                )
            )
    elif tag == "RACK":
        deferredCommand = (fields.get("cmd") or "").strip().upper()
        commandType = deferredCommand.lower() if deferredCommand in {"RECOVER", "RESTART"} else "rail"
        requestedValue = (
            {"level": _optional_int(fields.get("level"))}
            if commandType == "recover"
            else (_rail_value(fields) if commandType == "rail" else None)
        )
        events.append(_transaction(commandType, "accepted", fields, envelope, line, requestedValue=requestedValue))
    elif tag == "RERR":
        commandType = _rerr_command_type(fields)
        if _is_overflow_terminal(fields):
            events.append(
                _transaction(
                    "rows" if commandType == "rail" else commandType,
                    "outcome_query_required",
                    fields,
                    envelope,
                    line,
                    error=fields.get("reason") or "terminal_too_long",
                )
            )
            return
        events.append(
            _transaction(
                commandType,
                "rejected",
                fields,
                envelope,
                line,
                requestedValue=(
                    {"level": _optional_int(fields.get("level"))}
                    if commandType == "recover"
                    else _rail_value(fields)
                    if commandType == "rail"
                    else None
                ),
                error=_transaction_error(fields),
            )
        )
        if commandType == "recover":
            events.append(
                RecoveryEvent(
                    kind="rejected",
                    expected=False,
                    resetReason=fields.get("reason", "unknown"),
                    details=dict(fields),
                )
            )
        elif commandType == "restart":
            events.append(
                RestartEvent(
                    phase="failed",
                    requestId=_optional_int(fields.get("id")),
                    kind=fields.get("kind", "manual"),
                    error=_transaction_error(fields),
                    rawFields=dict(fields),
                )
            )


def _decode_mode_or_profile_tx(
    tag: str,
    fields: dict[str, str],
    envelope: TransportEnvelope,
    line: str,
    events: list[Any],
) -> None:
    if tag == "MACK":
        events.append(
            _transaction(
                "mode",
                "accepted",
                fields,
                envelope,
                line,
                oldValue=fields.get("old"),
                requestedValue=fields.get("new"),
            )
        )
    elif tag == "MAPP":
        events.append(
            _transaction(
                "mode",
                "applied",
                fields,
                envelope,
                line,
                oldValue=fields.get("old"),
                requestedValue=fields.get("new"),
                appliedValue=fields.get("new"),
            )
        )
    elif tag == "MERR":
        if _is_overflow_terminal(fields):
            events.append(
                _transaction(
                    "mode",
                    "outcome_query_required",
                    fields,
                    envelope,
                    line,
                    oldValue=fields.get("old"),
                    requestedValue=fields.get("new"),
                    error=fields.get("reason") or "terminal_too_long",
                )
            )
            return
        events.append(
            _transaction(
                "mode",
                "failed",
                fields,
                envelope,
                line,
                oldValue=fields.get("old"),
                requestedValue=fields.get("new"),
                error=_transaction_error(fields),
            )
        )
    elif tag == "RMACK":
        requestedProfile = _row_profile(fields.get("new") or fields.get("profile") or fields.get("requested"))
        oldProfile = _row_profile(fields.get("old"))
        if requestedProfile is not None:
            events.append(
                _transaction(
                    "row_modes",
                    "accepted",
                    fields,
                    envelope,
                    line,
                    oldValue=oldProfile,
                    requestedValue=requestedProfile,
                )
            )
    elif tag == "RMAPP":
        appliedProfile = _row_profile(fields.get("new") or fields.get("profile") or fields.get("applied"))
        oldProfile = _row_profile(fields.get("old"))
        if appliedProfile is not None:
            events.append(
                _transaction(
                    "row_modes",
                    "applied",
                    fields,
                    envelope,
                    line,
                    oldValue=oldProfile,
                    requestedValue=appliedProfile,
                    appliedValue=appliedProfile,
                )
            )
    elif tag == "RMERR":
        if _is_overflow_terminal(fields):
            events.append(
                _transaction(
                    "row_modes",
                    "outcome_query_required",
                    fields,
                    envelope,
                    line,
                    oldValue=_row_profile(fields.get("old")),
                    requestedValue=_row_profile(fields.get("new") or fields.get("profile") or fields.get("requested")),
                    error=fields.get("reason") or "terminal_too_long",
                )
            )
            return
        events.append(
            _transaction(
                "row_modes",
                "failed",
                fields,
                envelope,
                line,
                oldValue=_row_profile(fields.get("old")),
                requestedValue=_row_profile(fields.get("new") or fields.get("profile") or fields.get("requested")),
                error=_transaction_error(fields),
            )
        )


def _decode_action_or_snapshot_tx(
    tag: str,
    fields: dict[str, str],
    envelope: TransportEnvelope,
    line: str,
    events: list[Any],
) -> None:
    if tag == "ACK" and fields.get("cmd"):
        commandType = _command_type(fields["cmd"])
        if commandType == "calibration":
            operation = (fields.get("v") or "").strip().upper()
            if operation in {"SAVE", "LOAD"}:
                commandType = f"calibration_{operation.lower()}"
        events.append(
            _transaction(
                commandType,
                "accepted",
                fields,
                envelope,
                line,
                requestedValue=_ack_requested_value(commandType, fields),
            )
        )
    elif tag == "FACK":
        fdc_phase = "complete" if fields.get("state") == "unchanged" else "accepted"
        events.append(_transaction("fdc_isolation", fdc_phase, fields, envelope, line))
    elif tag == "FAPP":
        events.append(_transaction("fdc_isolation", "applied", fields, envelope, line, appliedValue="ON"))
    elif tag == "FERR":
        events.append(_transaction("fdc_isolation", "failed", fields, envelope, line, error=_transaction_error(fields)))
    elif tag in {"CALSV", "CALLD"}:
        commandType = "calibration_save" if tag == "CALSV" else "calibration_load"
        successful = fields.get("state") not in {"rejected", "failed", "error"} and _error_is_zero(fields.get("err"))
        events.append(
            _transaction(
                commandType,
                "complete" if successful else "failed",
                fields,
                envelope,
                line,
                appliedValue=dict(fields) if successful else None,
                error=None if successful else _transaction_error(fields),
            )
        )
    elif tag == "USBSTREAM":
        state = fields.get("state", "snapshot").lower()
        events.append(
            _transaction(
                "usb_stream",
                "applied" if state == "applied" else "snapshot",
                fields,
                envelope,
                line,
                appliedValue=(fields.get("v") or "UNKNOWN").upper(),
            )
        )
    elif tag == "CAPS2":
        caps_items = tuple(item for item in fields.get("caps", "").split("/") if item)
        events.append(_transaction("caps2", "snapshot", fields, envelope, line, appliedValue=caps_items))
    elif tag == "WIFIREQ":
        events.append(
            _transaction(
                "wifi",
                "accepted",
                fields,
                envelope,
                line,
                requestedValue=dict(fields),
            )
        )
    elif tag == "WTERM":
        outcome = (fields.get("state") or fields.get("outcome") or "").strip().lower()
        phase = "applied" if outcome in {"applied", "ok", "complete", "completed"} else "rejected"
        events.append(
            _transaction(
                "wifi",
                phase,
                fields,
                envelope,
                line,
                appliedValue=dict(fields) if phase == "applied" else None,
                error=None if phase == "applied" else _transaction_error(fields),
            )
        )
    elif tag == "WIFI":
        events.append(_transaction("wifi", "snapshot", fields, envelope, line, appliedValue=dict(fields)))
    elif tag == "MODE":
        events.append(_transaction("device_state", "snapshot", fields, envelope, line, appliedValue=dict(fields)))
    elif tag == "ROWS":
        events.append(_transaction("rows", "snapshot", fields, envelope, line, appliedValue=_optional_int(fields.get("active"))))
    elif tag == "ROWMODES":
        events.append(_transaction("row_modes", "snapshot", fields, envelope, line, appliedValue=_row_profile(fields.get("active"))))
    elif tag == "ERR" and fields.get("cmd"):
        events.append(_transaction(_command_type(fields["cmd"]), "rejected", fields, envelope, line, error=_transaction_error(fields)))
    elif tag == "BAPP":
        commandType = _command_type(fields.get("cmd", "BATNOW"))
        events.append(
            _transaction(
                commandType,
                "complete" if _error_is_zero(fields.get("err")) else "failed",
                fields,
                envelope,
                line,
                appliedValue={"durationUs": _optional_int(fields.get("durationUs"))},
                error=None if _error_is_zero(fields.get("err")) else _transaction_error(fields),
            )
        )
    elif tag == "BATPERIOD":
        status = fields.get("status", "snapshot").lower()
        phase = status if status in {"applied", "rejected"} else "snapshot"
        value = {"enabled": _optional_bool(fields.get("enabled")), "periodMs": _optional_int(fields.get("periodMs"))}
        events.append(
            _transaction(
                "battery_period",
                phase,
                fields,
                envelope,
                line,
                requestedValue=value if phase != "snapshot" else None,
                appliedValue=value if phase == "applied" else None,
                error=_transaction_error(fields) if phase == "rejected" else None,
            )
        )
    elif tag == "ADS":
        adsEvent = _ads_identity_event(fields, envelope, line)
        events.append(adsEvent)
        events.append(
            _transaction(
                "ads_identity",
                "complete",
                fields,
                envelope,
                line,
                state=adsEvent.state,
                appliedValue=adsEvent.chip if adsEvent.identityValid else None,
            )
        )
    elif tag == "ADSCHK":
        adsEvent = _ads_check_event(fields, envelope, line)
        events.append(adsEvent)
        events.append(
            _transaction(
                "ads_check",
                "checking" if adsEvent.ok else "failed",
                fields,
                envelope,
                line,
                state=adsEvent.state,
                error=None if adsEvent.ok else "ADS register/identity check failed",
            )
        )
    elif tag == "ADSCHKSTAT":
        adsEvent = _ads_check_statistics_event(fields, envelope, line)
        events.append(adsEvent)
        events.append(
            _transaction(
                "ads_check",
                "complete" if adsEvent.ok else "failed",
                fields,
                envelope,
                line,
                state=adsEvent.state,
                error=None if adsEvent.ok else _ads_failure_detail(adsEvent),
            )
        )


def _transaction(
    commandType: str,
    phase: str,
    fields: dict[str, str],
    envelope: TransportEnvelope,
    line: str,
    *,
    oldValue: Any | None = None,
    requestedValue: Any | None = None,
    appliedValue: Any | None = None,
    state: str | None = None,
    error: str | None = None,
) -> CommandTransactionEvent:
    try:
        firmware_session = normalize_firmware_session_id(fields.get("session"))
    except ValueError:
        firmware_session = ""
    return CommandTransactionEvent(
        commandType=commandType,
        phase=phase,
        requestId=_optional_int(
            fields.get("id")
            or fields.get("rid")
            or fields.get("appliedId")
            or fields.get("requestId")
        ),
        state=state or fields.get("state") or fields.get("status"),
        oldValue=oldValue,
        requestedValue=requestedValue,
        appliedValue=appliedValue,
        generation=_optional_int(fields.get("gen") or fields.get("generation")),
        frameSeq=_optional_int(fields.get("seq")),
        error=error,
        rawFields=dict(fields),
        sessionGeneration=envelope.sessionGeneration,
        rawText=line,
        firmwareSession=firmware_session,
        bootId=_optional_int(fields.get("bootId")),
        configRevision=_optional_int(fields.get("rev")),
        boundarySeq=_optional_int(fields.get("boundary")),
        identityKnown=_optional_bool(fields.get("identityKnown")),
        connectionGeneration=envelope.connectionGeneration,
        ownerToken=envelope.ownerToken,
    )


def _is_rail_response(fields: dict[str, str]) -> bool:
    return fields.get("source") == "external" or "avdd" in fields or "avss" in fields


def _rail_value(fields: dict[str, str]) -> dict[str, Any]:
    return {
        "avddUv": _optional_int(fields.get("avdd")),
        "avssUv": _optional_int(fields.get("avss")),
        "source": fields.get("source"),
    }


def _command_type(command: str) -> str:
    normalized = command.strip().upper()
    return {
        "MODE": "mode",
        "ROWMODES": "row_modes",
        "ROWS": "rows",
        "ROWLIMIT": "rows",
        "SCANROWS": "rows",
        "CONFIG": "config",
        "CONFIG?": "config",
        "RAILCFG": "rail",
        "ADSCHK": "ads_check",
        "ADS?": "ads_identity",
        "BATNOW": "battery_now",
        "BATD": "battery_diagnostic",
        "BATPERIOD": "battery_period",
        "FDCISO": "fdc_isolation",
        "USBSTREAM": "usb_stream",
        "RECOVER": "recover",
        "RESTART": "restart",
        "CAL": "calibration",
        "WIFI": "wifi",
    }.get(normalized, normalized.lower())


def _ack_requested_value(commandType: str, fields: dict[str, str]) -> Any | None:
    if commandType == "ads_check":
        return _optional_int(fields.get("samples"))
    if commandType == "battery_period":
        return {
            "enabled": _optional_bool(fields.get("enabled")),
            "periodMs": _optional_int(fields.get("periodMs")),
        }
    if commandType in {"calibration_save", "calibration_load"}:
        return (fields.get("v") or "").upper()
    remaining = {key: value for key, value in fields.items() if key not in {"cmd", "id", "status", "state"}}
    return remaining or None
