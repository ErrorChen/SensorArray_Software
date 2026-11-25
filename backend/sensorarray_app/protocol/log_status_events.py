from __future__ import annotations

from typing import Any

from sensorarray_app.domain.battery import parse_battery_fields
from sensorarray_app.domain.models import (
    AdsDiagnosticEvent,
    BootInfo,
    BuildInfo,
    CalibrationInfo,
    FdcIsolationInfo,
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
    _split_float_tuple,
    _split_int_tuple,
    _split_sequence_range,
    _transaction_error,
)


def decode_status_and_telemetry_events(
    tag: str,
    fields: dict[str, str],
    envelope: TransportEnvelope,
) -> list[Any]:
    events: list[Any] = []
    if tag in BATTERY_TAGS:
        events.append(parse_battery_fields(fields, envelope.receivedWallTime))
    if tag in {"ARL", "RAIL"}:
        events.append(_rail_telemetry(fields, envelope))
    typed = _typed_status_event(tag, fields, envelope)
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
    explicitFresh = _optional_bool(fields.get("fresh"))
    if explicitFresh is not None:
        fresh = explicitFresh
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
        age=_optional_int(fields.get("age")),
        ageMs=_optional_int(fields.get("ageMs")),
        source=source,
        reason=fields.get("reason") or state,
        timestamp=float(envelope.receivedWallTime),
        rawFields=dict(fields),
        avddUv=_optional_int(fields.get("avdd") or fields.get("avddUv")),
        avssUv=_optional_int(fields.get("avss") or fields.get("avssUv")),
        bootId=envelope.bootId,
    )


def _typed_status_event(tag: str, fields: dict[str, str], envelope: TransportEnvelope) -> Any | None:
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
        )
    if tag == "PROTO":
        version = fields.get("version", "")
        wires = fields.get("wires", "").lower()
        ctrl_max = _int(fields.get("ctrlMax"), 0)
        data_max = _int(fields.get("dataMax"), 0)
        channels = tuple(item for item in fields.get("channels", "").split("/") if item)
        incompatibility = ""
        if version != "1":
            incompatibility = f"unsupported protocol version {version or 'missing'}"
        elif wires != "ascii":
            incompatibility = f"unsupported wire encoding {wires or 'missing'}"
        elif ctrl_max < 512 or data_max < 1536:
            incompatibility = "firmware message limits are below the 8045 contract"
        elif not {"CTRL", "DATA", "LOG", "LIFECYCLE"}.issubset(set(channels)):
            incompatibility = "firmware channels do not include the 8045 lifecycle contract"
        return ProtocolInfo(version, wires, ctrl_max, data_max, channels, not incompatibility, incompatibility, dict(fields))
    if tag == "BUILD":
        return BuildInfo(
            idf=fields.get("idf", ""),
            target=fields.get("target", ""),
            project=fields.get("project", ""),
            proto=fields.get("proto", ""),
            rawFields=dict(fields),
        )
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
