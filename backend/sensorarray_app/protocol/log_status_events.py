from __future__ import annotations

from typing import Any

from sensorarray_app.domain.battery import parse_battery_fields
from sensorarray_app.domain.config_identity import (
    CONFIG_MODES,
    FIRMWARE_STATES,
    AdsFaultEvent,
    ConfigurationSnapshotEvent,
    DomainTerminalStatus,
    FirmwareConfigIdentity,
    PreviewFrameEvent,
    describe_esp_error,
    expand_profile,
    normalize_firmware_session_id,
)
from sensorarray_app.domain.models import (
    AdsDiagnosticEvent,
    BootInfo,
    BuildInfo,
    CalibrationInfo,
    FdcIsolationInfo,
    ParserErrorEvent,
    PerformanceInfo,
    ProtocolInfo,
    RailTelemetry,
    ReadyInfo,
    TransportEnvelope,
    UsbStreamInfo,
)
from sensorarray_app.protocol.log_tags_and_fields import (
    BATTERY_TAGS,
    _int,
    _metric_value,
    _optional_bool,
    _optional_float,
    _optional_int,
    _optional_uint_sentinel,
    _split_float_tuple,
    _split_int_tuple,
    _split_sequence_range,
    _transaction_error,
)
from sensorarray_app.protocol.wire_validation import parse_header_identity

_TERMINAL_OUTCOMES = frozenset({"none", "applied", "rejected"})
_ADS_FAULT_TAGS = frozenset({"ADSFAULT", "ADSFAULTRAIL", "ADSFAULTCTX", "ADSFAULTREG", "ADSFAULTTXN"})
_USB_BACKEND_CAPS = ("usb_cdc_data_v1", "usb_vendor_bulk_v1", "usb_usj_legacy_v1")


def decode_status_and_telemetry_events(
    tag: str,
    fields: dict[str, str],
    envelope: TransportEnvelope,
    line: str = "",
) -> list[Any]:
    events: list[Any] = []
    if tag in BATTERY_TAGS:
        events.append(parse_battery_fields(fields, envelope.receivedWallTime))
    if tag in {"ARL", "RAIL"}:
        events.append(_rail_telemetry(fields, envelope))
    typed = _typed_status_event(tag, fields, envelope, line)
    if typed is not None:
        events.append(typed)
    if tag == "MODE" and "fdcSd" in fields:
        events.append(
            FdcIsolationInfo(
                sd=fields.get("fdcSd", "unknown"),
                verified=_optional_bool(fields.get("fdcSdVerified")) is True,
                restartRequired=_optional_bool(fields.get("fdcRestartRequired")) is True,
                state="snapshot",
                requestId=_optional_int(fields.get("rid")),
                rawFields=dict(fields),
            )
        )
    return events


def _rail_telemetry(fields: dict[str, str], envelope: TransportEnvelope) -> RailTelemetry:
    state = (fields.get("rs") or fields.get("state") or "unknown").strip().lower()
    valid = _optional_bool(fields.get("rv") or fields.get("valid"))
    explicit_fresh = _optional_bool(fields.get("fresh"))
    if explicit_fresh is not None:
        fresh = explicit_fresh
    elif state in {"stale", "hold", "bad", "invalid", "fault", "error", "missing"}:
        fresh = False
    elif state in {"ok", "fresh", "valid"}:
        fresh = valid
    else:
        fresh = None
    source = (fields.get("src") or fields.get("source") or "internal_monitor").strip().lower()
    if source in {"monitor", "internal", "ads_monitor", "internal-monitor"}:
        source = "internal_monitor"
    return RailTelemetry(
        railSpanUv=_optional_int(fields.get("railSpanUv") or fields.get("spanUv") or fields.get("span") or fields.get("rail")),
        valid=valid,
        fresh=fresh,
        age=_optional_uint_sentinel(fields.get("age")),
        ageMs=_optional_uint_sentinel(fields.get("ageMs")),
        source=source,
        reason=fields.get("reason") or state,
        timestamp=float(envelope.receivedWallTime),
        rawFields=dict(fields),
        avddUv=_optional_int(fields.get("avdd") or fields.get("avddUv")),
        avssUv=_optional_int(fields.get("avss") or fields.get("avssUv")),
        bootId=_optional_uint_sentinel(fields.get("bootId")) if "bootId" in fields else envelope.bootId,
        splitUv=_optional_int(fields.get("split")),
        aincomUv=_optional_int(fields.get("aincom")),
        uncertaintyUv=_optional_int(fields.get("uncertaintyUv")),
        calUs=_optional_uint_sentinel(fields.get("calUs")),
        firmwareSession=str(fields.get("session") or ""),
        ownerToken=envelope.ownerToken,
    )


def _typed_status_event(
    tag: str,
    fields: dict[str, str],
    envelope: TransportEnvelope,
    line: str = "",
) -> Any | None:
    if tag == "BOOT":
        boot_id = _optional_int(fields.get("bootId"))
        if boot_id is None:
            return None
        return BootInfo(
            boot=_optional_int(fields.get("boot")),
            bootId=boot_id,
            reset=fields.get("reset", "unknown"),
            stage=fields.get("stage", "unknown"),
            err=fields.get("err", "0x0"),
            seq=_optional_int(fields.get("seq")),
            heap=_optional_int(fields.get("heap")),
            heapMin=_optional_int(fields.get("heapMin")),
            prevStage=fields.get("prevStage"),
            prevErr=fields.get("prevErr"),
            prevHeap=_optional_int(fields.get("prevHeap")),
            guard=fields.get("guard"),
            autoRestarts=_optional_int(fields.get("autoRestarts")),
            windowAgeS=_optional_int(fields.get("windowAgeS")),
            ready=_optional_bool(fields.get("ready")),
            sessionGeneration=envelope.sessionGeneration,
            connectionGeneration=envelope.connectionGeneration,
            rawFields=dict(fields),
            ownerToken=envelope.ownerToken,
        )
    if tag == "READY":
        ready = _optional_bool(fields.get("ready"))
        if ready is None:
            return None
        return ReadyInfo(
            ready=ready,
            stage=fields.get("stage", "unknown"),
            err=fields.get("err", "0x0"),
            bootId=_optional_int(fields.get("bootId")),
            boot=_optional_int(fields.get("boot")),
            sessionGeneration=envelope.sessionGeneration,
            connectionGeneration=envelope.connectionGeneration,
            rawFields=dict(fields),
            ownerToken=envelope.ownerToken,
        )
    if tag == "PROTO":
        return _decode_proto_info(fields)
    if tag == "BUILD":
        return BuildInfo(
            idf=fields.get("idf", ""),
            target=fields.get("target", ""),
            project=fields.get("project", ""),
            proto=fields.get("proto", ""),
            rawFields=dict(fields),
            version=fields.get("version", ""),
            elfSha256=fields.get("elfSha256", ""),
        )
    if tag == "CONFIG":
        return _decode_config_snapshot(fields, envelope, line)
    if tag == "B20":
        return _decode_preview_frame(fields, envelope, line)
    if tag in _ADS_FAULT_TAGS:
        return _decode_ads_fault(tag, fields, envelope, line)
    if tag in {
        "PERF", "SF50", "TR50", "OT50", "BL50", "I2C50", "ADS50",
        "ADST50", "STK50", "TXDROP", "CTRLDROP", "T50", "R50", "P50", "H50",
    }:
        output_fps = _split_float_tuple(fields.get("ofps"))
        drops = _split_int_tuple(fields.get("drop") or fields.get("dropOut"))
        queues = _split_int_tuple(fields.get("q"))
        sequence_start, sequence_end = _split_sequence_range(fields.get("seq"))
        bad = _split_int_tuple(fields.get("bad"))
        return PerformanceInfo(
            kind=tag,
            physicalCaptureFps=_optional_float(fields.get("cfps")),
            emittedFps=_optional_float(fields.get("efps")),
            outputFps=output_fps[0] if len(output_fps) == 1 else None,
            firmwareDrops=sum(drops) if drops else None,
            outputFpsBySink=output_fps,
            firmwareDropsBySink=drops,
            queueDepthBySink=queues,
            sequenceStart=sequence_start,
            sequenceEnd=sequence_end,
            frameCount=_optional_int(fields.get("n")),
            staleFrames=bad[0] if len(bad) >= 1 else None,
            mixedFrames=bad[1] if len(bad) >= 2 else None,
            invalidFrames=bad[2] if len(bad) >= 3 else None,
            sourceTransport=str(envelope.source),
            sessionGeneration=envelope.sessionGeneration,
            connectionGeneration=envelope.connectionGeneration,
            bootId=envelope.bootId,
            metrics={key: _metric_value(value) for key, value in fields.items()},
            rawFields=dict(fields),
            ownerToken=envelope.ownerToken,
        )
    if tag == "USBSTREAM":
        mode = (fields.get("v") or "UNKNOWN").upper()
        return UsbStreamInfo(
            mode=mode,
            dataEvery=max(0, _int(fields.get("dataEvery"), 0)),
            diagEvery=max(0, _int(fields.get("diagEvery"), 0)),
            state=fields.get("state", "snapshot"),
            rawFields=dict(fields),
        )
    if tag in {"FDCISO", "FACK", "FAPP", "FERR"}:
        state = fields.get("state") or ("snapshot" if tag == "FDCISO" else tag.lower())
        return FdcIsolationInfo(
            sd=fields.get("sd", "unknown"),
            verified=_optional_bool(fields.get("verified")) is True,
            restartRequired=_optional_bool(fields.get("restartRequired")) is True,
            state=state,
            requestId=_optional_int(fields.get("id")),
            error=_transaction_error(fields) if tag == "FERR" else None,
            rawFields=dict(fields),
        )
    if tag in {"CAL", "CALSV", "CALLD"}:
        return CalibrationInfo(
            source=fields.get("source", "0"),
            schema=_optional_int(fields.get("schema")),
            valid=_optional_bool(fields.get("valid")) is True,
            boardId=fields.get("boardId"),
            hardwareRev=_optional_int(fields.get("hardwareRev")),
            payloadLength=_optional_int(fields.get("payloadLength")),
            state=fields.get("state", "snapshot"),
            rawFields=dict(fields),
        )
    return None


def _decode_proto_info(fields: dict[str, str]) -> ProtocolInfo:
    version = fields.get("version", "").strip()
    wires = fields.get("wires", "").strip().lower()
    ctrl_max = _int(fields.get("ctrlMax"), 0)
    data_max = _int(fields.get("dataMax"), 0)
    channels = tuple(item for item in fields.get("channels", "").split("/") if item)
    caps = tuple(item for item in fields.get("caps", "").split("/") if item)
    cap_set = set(caps)
    usb_backend = next((item for item in caps if item in _USB_BACKEND_CAPS), "")
    supports_config_identity = "config_identity_v1" in cap_set
    supports_config_query = "config_query_v1" in cap_set
    supports_session64 = "session64" in cap_set
    supports_caps2 = "caps2_v1" in cap_set
    incompatibility = ""
    if version == "2":
        if wires != "ascii":
            incompatibility = f"unsupported wire encoding {wires or 'missing'}"
        elif ctrl_max < 512 or data_max < 2304:
            incompatibility = "firmware v2 message limits are below the 5cc4d7d contract"
        elif not {"CTRL", "DATA", "LOG", "LIFECYCLE"}.issubset(set(channels)):
            incompatibility = "firmware channels do not include the v2 lifecycle contract"
        elif not {"config_identity_v1", "config_query_v1", "session64"}.issubset(cap_set):
            incompatibility = "firmware v2 is missing required config identity/query/session64 capabilities"
    elif version == "1":
        if wires != "ascii":
            incompatibility = f"unsupported wire encoding {wires or 'missing'}"
        elif ctrl_max < 512 or data_max < 1536:
            incompatibility = "firmware message limits are below the 8045 contract"
        elif not {"CTRL", "DATA", "LOG", "LIFECYCLE"}.issubset(set(channels)):
            incompatibility = "firmware channels do not include the 8045 lifecycle contract"
    else:
        incompatibility = f"unsupported protocol version {version or 'missing'}"
    return ProtocolInfo(
        version=version,
        wires=wires,
        ctrlMax=ctrl_max,
        dataMax=data_max,
        channels=channels,
        compatible=not incompatibility,
        incompatibility=incompatibility,
        rawFields=dict(fields),
        capabilities=caps,
        legacyGenPolicy=fields.get("legacyGen", ""),
        railMonitorCapability=fields.get("railMonitor", "unknown"),
        adcCrc=fields.get("adcCrc", ""),
        usbBackendCapability=usb_backend,
        supportsConfigIdentity=supports_config_identity,
        supportsConfigQuery=supports_config_query,
        supportsSession64=supports_session64,
        supportsCaps2=supports_caps2,
    )


def _decode_config_snapshot(
    fields: dict[str, str],
    envelope: TransportEnvelope,
    line: str,
) -> ConfigurationSnapshotEvent | ParserErrorEvent:
    try:
        session_id = normalize_firmware_session_id(fields.get("session"))
        if not session_id:
            raise ValueError("missing session")
        boot_id = _require_uint32(fields, "bootId")
        revision = _require_uint32(fields, "rev")
        boundary = _require_uint32(fields, "boundary")
        state = str(fields.get("state") or "").strip().upper()
        if state not in FIRMWARE_STATES:
            raise ValueError(f"unsupported state {state or 'missing'}")
        mode = str(fields.get("mode") or "").strip().upper()
        if mode not in CONFIG_MODES:
            raise ValueError(f"unsupported mode {mode or 'missing'}")
        rows = _require_uint32(fields, "rows")
        if not (1 <= rows <= 8):
            raise ValueError(f"rows out of range: {rows}")
        profile = expand_profile(fields["profile"])
        state_err_hex = fields.get("err", "0x0")
        state_err = _require_int(state_err_hex, "err")
        identity = FirmwareConfigIdentity(
            sessionId=session_id,
            bootId=boot_id,
            revision=revision,
            appliedFrameBoundary=boundary,
            modeGeneration=_require_uint32(fields, "mgen"),
            modeRequestId=_require_uint32(fields, "mrid"),
            rowsGeneration=_require_uint32(fields, "rgen"),
            rowsRequestId=_require_uint32(fields, "rrid"),
            profileGeneration=_require_uint32(fields, "pgen"),
            profileRequestId=_require_uint32(fields, "prid"),
            state=state,
            mode=mode,
            rows=rows,
            profile=profile,
        )
        return ConfigurationSnapshotEvent(
            identity=identity,
            stateError=state_err,
            stateErrorHex=state_err_hex,
            modeTerminal=_decode_domain_terminal(fields, "m"),
            profileTerminal=_decode_domain_terminal(fields, "p"),
            rowsTerminal=_decode_domain_terminal(fields, "r"),
            sessionGeneration=envelope.sessionGeneration,
            connectionGeneration=envelope.connectionGeneration,
            ownerToken=envelope.ownerToken,
            source=envelope.source,
            receivedTime=float(envelope.receivedWallTime),
            rawText=line,
            rawFields=dict(fields),
        )
    except (KeyError, ValueError) as exc:
        return ParserErrorEvent(
            source=envelope.source,
            channel=envelope.channel,
            reason="bad_config_snapshot",
            detail=f"invalid CONFIG snapshot: {exc}",
            sessionGeneration=envelope.sessionGeneration,
            rawText=line,
        )


def _decode_domain_terminal(fields: dict[str, str], prefix: str) -> DomainTerminalStatus:
    term_id = _require_uint32(fields, f"{prefix}termId")
    outcome = str(fields.get(f"{prefix}term") or "").strip().lower()
    if outcome not in _TERMINAL_OUTCOMES:
        raise ValueError(f"{prefix}term invalid: {outcome or 'missing'}")
    err_hex = fields[f"{prefix}err"]
    err_code = _require_int(err_hex, f"{prefix}err")
    return DomainTerminalStatus(
        terminalId=term_id,
        outcome=outcome,
        errorCode=err_code,
        errorHex=err_hex,
    )


def _decode_preview_frame(fields: dict[str, str], envelope: TransportEnvelope, line: str) -> PreviewFrameEvent:
    identity = None
    try:
        identity = parse_header_identity(fields, kind="B20")
    except ValueError:
        identity = None
    return PreviewFrameEvent(
        seq=_optional_int(fields.get("seq")),
        rows=_optional_int(fields.get("rows")),
        legacyGeneration=_optional_int(fields.get("gen")),
        legacyRequestId=_optional_int(fields.get("rid")),
        identity=identity,
        fields=dict(fields),
        sourceTransport=str(envelope.source),
        sessionGeneration=envelope.sessionGeneration,
        connectionGeneration=envelope.connectionGeneration,
        ownerToken=envelope.ownerToken,
        rawText=line,
        previewOnly=True,
    )


def _decode_ads_fault(
    tag: str,
    fields: dict[str, str],
    envelope: TransportEnvelope,
    line: str,
) -> AdsFaultEvent:
    original_error = _optional_int(fields.get("originalError"))
    if original_error is None:
        original_error = _optional_int(fields.get("err"))
    cleanup_error = _optional_int(fields.get("cleanupError"))
    return AdsFaultEvent(
        kind=tag,
        bootId=_optional_int(fields.get("bootId")),
        seq=_optional_int(fields.get("seq")),
        originalError=original_error,
        cleanupError=cleanup_error,
        originalErrorName=describe_esp_error(original_error),
        cleanupErrorName=describe_esp_error(cleanup_error),
        fields=dict(fields),
        sourceTransport=str(envelope.source),
        sessionGeneration=envelope.sessionGeneration,
        connectionGeneration=envelope.connectionGeneration,
        ownerToken=envelope.ownerToken,
        rawText=line,
    )


def _require_uint32(fields: dict[str, str], key: str) -> int:
    value = _require_int(fields[key], key)
    if not (0 <= value <= 0xFFFFFFFF):
        raise ValueError(f"{key}={value} out of uint32 range")
    return value


def _require_int(raw: str, key: str) -> int:
    text = str(raw).strip()
    if not text or len(text) > 24:
        raise ValueError(f"{key} malformed")
    return int(text, 0)


def _ads_identity_event(fields: dict[str, str], envelope: TransportEnvelope, line: str) -> AdsDiagnosticEvent:
    chip = fields.get("chip", "unknown")
    identityValid = _optional_bool(fields.get("valid"))
    confirmed = identityValid is True and chip in {"1262", "1263"}
    return AdsDiagnosticEvent(
        eventType="identity",
        state="confirmed" if confirmed else "unconfirmed",
        chip=chip,
        identityValid=identityValid,
        ok=confirmed,
        rawFields=dict(fields),
        sessionGeneration=envelope.sessionGeneration,
        rawText=line,
    )


def _ads_check_event(fields: dict[str, str], envelope: TransportEnvelope, line: str) -> AdsDiagnosticEvent:
    ok = _optional_bool(fields.get("ok")) is True
    return AdsDiagnosticEvent(
        eventType="check",
        state="checking" if ok else "failed",
        requestId=_optional_int(fields.get("id")),
        chip=fields.get("chip", "unknown"),
        identityValid=fields.get("chip") in {"1262", "1263"},
        ok=ok,
        rawFields=dict(fields),
        sessionGeneration=envelope.sessionGeneration,
        rawText=line,
    )


def _ads_check_statistics_event(
    fields: dict[str, str],
    envelope: TransportEnvelope,
    line: str,
) -> AdsDiagnosticEvent:
    requestedSamples = _optional_int(fields.get("samples"))
    freshSamples = _optional_int(fields.get("fresh"))
    spiErrors = _optional_int(fields.get("spi"))
    drdyTimeouts = _optional_int(fields.get("timeout"))
    staleSamples = _optional_int(fields.get("stale"))
    statusErrors = _optional_int(fields.get("statusErr"))
    resetCount = _optional_int(fields.get("reset"))
    restoreResult = fields.get("restore")
    requiredCounts = (spiErrors, drdyTimeouts, staleSamples, statusErrors, resetCount)
    ok = (
        requestedSamples is not None
        and freshSamples == requestedSamples
        and all(value == 0 for value in requiredCounts)
        and restoreResult == "ok"
    )
    return AdsDiagnosticEvent(
        eventType="statistics",
        state="completed" if ok else "failed",
        requestId=_optional_int(fields.get("id")),
        ok=ok,
        requestedSamples=requestedSamples,
        freshSamples=freshSamples,
        changedSamples=_optional_int(fields.get("changed")),
        periodMinUs=_optional_int(fields.get("periodMinUs")),
        periodAverageUs=_optional_int(fields.get("periodAvgUs")),
        periodMaxUs=_optional_int(fields.get("periodMaxUs")),
        spiErrors=spiErrors,
        drdyTimeouts=drdyTimeouts,
        staleSamples=staleSamples,
        statusErrors=statusErrors,
        resetCount=resetCount,
        restoreResult=restoreResult,
        durationUs=_optional_int(fields.get("durationUs")),
        rawFields=dict(fields),
        sessionGeneration=envelope.sessionGeneration,
        rawText=line,
    )


def _ads_failure_detail(event: AdsDiagnosticEvent) -> str:
    return (
        "ADS check failed: "
        f"fresh={event.freshSamples}/{event.requestedSamples},spi={event.spiErrors},"
        f"timeout={event.drdyTimeouts},stale={event.staleSamples},"
        f"statusErr={event.statusErrors},reset={event.resetCount},restore={event.restoreResult}"
    )
