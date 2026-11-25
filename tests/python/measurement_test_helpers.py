from __future__ import annotations

import time
from dataclasses import replace
from pathlib import Path

import numpy as np

from sensorarray_app.domain.models import (
    CapacitanceFrame,
    CommandTransactionEvent,
    MeasurementFrame,
    MixedMeasurementFrame,
    RowMeasurement,
    TransportEnvelope,
)
from sensorarray_app.protocol.log_protocol import TextLogProtocol
from sensorarray_app.protocol.registry import ProtocolRegistry
from sensorarray_backend.core.runtime import BackendRuntime

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "current_protocol"
PROFILE = ("RES", "VOLT", "VOLT", "CAP", "CAP", "VOLT", "VOLT", "RES")


def command_event(
    phase: str,
    request_id: int | None,
    *,
    requested=None,
    applied=None,
    generation: int | None = None,
    seq: int | None = None,
    error: str | None = None,
) -> CommandTransactionEvent:
    return CommandTransactionEvent(
        commandType="row_modes",
        phase=phase,
        requestId=request_id,
        requestedValue=requested,
        appliedValue=applied,
        generation=generation,
        frameSeq=seq,
        error=error,
        sessionGeneration=0,
    )


def row_measurement(row: int, mode: str, value: float) -> RowMeasurement:
    unit, scale, multiplier = {
        "CAP": ("pF", -6, 1_000_000.0),
        "VOLT": ("V", -6, 1_000_000.0),
        "RES": ("ohm", -3, 1_000.0),
    }[mode]
    physical = np.full(8, value, dtype=np.float64)
    raw_fixed = np.rint(physical * multiplier).astype(np.float64)
    valid = np.ones(8, dtype=bool)
    errors = np.zeros(8, dtype=bool)
    error_codes = np.zeros(8, dtype=np.uint8)
    pga = None if mode == "CAP" else np.ones(8, dtype=np.uint8)
    bypass = None if mode == "CAP" else np.zeros(8, dtype=bool)
    return RowMeasurement(
        row=row,
        mode=mode,
        unit=unit,
        scale=scale,
        rawFixedValues=raw_fixed,
        physicalValues=physical,
        validMask=valid,
        freshMask=valid.copy(),
        errorMask=errors,
        errorCodes=error_codes,
        errorReasons=("",) * 8,
        pgaValues=pga,
        pgaBypassMask=bypass,
        reference=None,
        railValid=True if mode != "CAP" else None,
        railAgeFrames=0 if mode != "CAP" else None,
        expectedMask=np.ones(8, dtype=bool),
        acquiredMask=np.ones(8, dtype=bool),
    )


def mixed_frame(seq: int, profile=PROFILE, cap_value: float = 6.3) -> MixedMeasurementFrame:
    profile = tuple(profile)
    row_frames = []
    for row, mode in enumerate(profile, start=1):
        value = cap_value if mode == "CAP" else (0.1 * row if mode == "VOLT" else 10_000.0 + row)
        row_frames.append(row_measurement(row, mode, value))
    return MixedMeasurementFrame(
        seq=seq,
        timestampUs=seq * 1_000,
        rows=8,
        cells=64,
        rowsGeneration=2,
        rowsRequestId=3,
        profileGeneration=11,
        profileRequestId=62,
        profile=profile,
        rowFrames=tuple(row_frames),
        sourceTransport="serial",
        sessionGeneration=0,
        receivedTime=time.time(),
        receivedMonotonicNs=time.monotonic_ns(),
        expectedMask=np.ones(64, dtype=bool),
        acquiredMask=np.ones(8 * 8, dtype=bool),
    )


def _envelope(payload: bytes, *, session_generation: int = 0) -> TransportEnvelope:
    return TransportEnvelope(
        source="replay",
        channel="data",
        deviceId="INTEGRATION_TEST",
        sessionGeneration=session_generation,
        receivedMonotonicNs=time.monotonic_ns(),
        receivedWallTime=time.time(),
        rawPayload=payload,
    )


def _measurement_fixture(name: str) -> MeasurementFrame:
    events = ProtocolRegistry().feed(_envelope((FIXTURES / name).read_bytes()))
    frames = [event for event in events if isinstance(event, MeasurementFrame)]
    assert len(frames) == 1
    return frames[0]


def _command_event(
    command_type: str,
    phase: str,
    request_id: int,
    *,
    old=None,
    requested=None,
    applied=None,
    generation: int | None = None,
    seq: int | None = None,
    state: str | None = None,
    error: str | None = None,
    raw_fields: dict[str, str] | None = None,
    session_generation: int = 0,
) -> CommandTransactionEvent:
    return CommandTransactionEvent(
        commandType=command_type,
        phase=phase,
        requestId=request_id,
        oldValue=old,
        requestedValue=requested,
        appliedValue=applied,
        generation=generation,
        frameSeq=seq,
        state=state,
        error=error,
        rawFields=raw_fields or {},
        sessionGeneration=session_generation,
        rawText=f"{command_type}:{phase}:{request_id}",
    )


def _cap_frame(seq: int, generation: int, request_id: int, value: float = 12.0) -> CapacitanceFrame:
    cells = 8
    corrected = np.full(cells, value, dtype=np.float64)
    raw_pf = corrected + 33.0
    return CapacitanceFrame(
        seq=seq,
        timestampUs=seq * 1000,
        rows=1,
        cells=cells,
        generation=generation,
        requestId=request_id,
        rowFreshMask=0x01,
        primaryFreshMask=0x01,
        secondaryFreshMask=0x01,
        badStaleCount=0,
        badMixedCount=0,
        badInvalidCount=0,
        rawFixedValues=np.rint(raw_pf * 1_000_000).astype(np.int64),
        rawPfValues=raw_pf,
        correctedPfValues=corrected,
        validMask=np.ones(cells, dtype=bool),
        sourceTransport="replay",
        sessionGeneration=0,
        receivedTime=time.time(),
        receivedMonotonicNs=time.monotonic_ns(),
    )


class _CommandTransport:
    source = "serial"

    def __init__(self) -> None:
        self.commands: list[str] = []

    def send_command(self, command: str) -> None:
        self.commands.append(command)

    def stop(self) -> None:
        return None


def _dispatch_log(
    runtime: BackendRuntime,
    line: str,
    *,
    session_generation: int = 0,
    source: str = "replay",
) -> None:
    envelope = replace(
        _envelope(b"", session_generation=session_generation),
        channel="log",
        source=source,
    )
    for event in TextLogProtocol().feed_line(line, envelope):
        runtime._handle_event(event)
