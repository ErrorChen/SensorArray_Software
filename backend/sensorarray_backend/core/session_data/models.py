from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np

from .coercion import (
    SESSION_SCHEMA_VERSION,
    _bool_matrix_from_json,
    _flat_bool_list,
    _flat_bool_matrix,
    _flat_int_list,
    _flat_int_matrix,
    _flat_numeric_list,
    _flat_numeric_matrix,
    _flat_string_list,
    _flat_string_matrix,
    _float_value,
    _int_value,
    _known_values,
    _matrix_from_json,
    _mode_unit_scale,
    _mode_value,
    _optional_float,
    _optional_int,
    _optional_profile,
    _optional_scale_tuple,
    _optional_string,
    _optional_string_tuple,
    _profile_tuple,
    _rows_value,
    _string_tuple,
)


@dataclass(frozen=True)
class SessionFrame:
    seq: int
    timeSeconds: float
    rows: int
    valuesPf: np.ndarray
    valid: np.ndarray
    source: str = "history"
    measurementMode: str = "CAP"
    unit: str = "pF"
    scale: int = -6
    physicalValues: np.ndarray | None = None
    rawFixed: np.ndarray | None = None
    fresh: np.ndarray | None = None
    errorCodes: np.ndarray | None = None
    pga: np.ndarray | None = None
    generation: int | None = None
    requestId: int | None = None
    sessionId: str = ""
    connectionGeneration: int = 0
    bootId: int | None = None
    deviceTimestampUs: int | None = None
    hostReceivedUtc: str = ""
    hostWallTime: float | None = None
    hostReceivedMonotonicNs: int | None = None
    frameKind: str | None = None
    expected: np.ndarray | None = None
    acquired: np.ndarray | None = None
    expectedKnown: np.ndarray | None = None
    acquiredKnown: np.ndarray | None = None
    freshKnown: np.ndarray | None = None
    error: np.ndarray | None = None
    errorReasons: np.ndarray | None = None
    pgaBypass: np.ndarray | None = None
    rowsGeneration: int | None = None
    rowsRequestId: int | None = None
    modeGeneration: int | None = None
    modeRequestId: int | None = None
    profileGeneration: int | None = None
    profileRequestId: int | None = None
    configuredRowProfile: tuple[str, ...] | None = None
    wireRowProfile: str | None = None
    rowModes: tuple[str, ...] | None = None
    rowUnits: tuple[str, ...] | None = None
    rowScales: tuple[int | None, ...] | None = None
    rail: dict[str, Any] | None = None
    firmwareSession: str = ""
    configRevision: int | None = None
    boundarySeq: int | None = None

    @property
    def mode(self) -> str:
        return _mode_value(self.measurementMode)

    def physical_values(self) -> np.ndarray:
        source = self.physicalValues if self.physicalValues is not None else self.valuesPf
        return np.asarray(source, dtype=np.float64).reshape(64)

    def values_matrix(self) -> np.ndarray:
        return self.physical_values().reshape(8, 8)

    def valid_matrix(self) -> np.ndarray:
        return np.asarray(self.valid, dtype=bool).reshape(8, 8)

    def fresh_values(self) -> np.ndarray:
        return (
            np.asarray(self.fresh, dtype=bool).reshape(64)
            if self.fresh is not None
            else np.zeros(64, dtype=bool)
        )

    def expected_values(self) -> np.ndarray:
        return np.asarray(self.expected, dtype=bool).reshape(64) if self.expected is not None else np.zeros(64, dtype=bool)

    def acquired_values(self) -> np.ndarray:
        return np.asarray(self.acquired, dtype=bool).reshape(64) if self.acquired is not None else np.zeros(64, dtype=bool)

    def expected_known_values(self) -> np.ndarray:
        return _known_values(self.expectedKnown, self.expected is not None)

    def acquired_known_values(self) -> np.ndarray:
        return _known_values(self.acquiredKnown, self.acquired is not None)

    def fresh_known_values(self) -> np.ndarray:
        return _known_values(self.freshKnown, self.fresh is not None)

    def error_values(self) -> np.ndarray:
        if self.error is not None:
            return np.asarray(self.error, dtype=bool).reshape(64)
        return self.error_code_values() >= 0

    def error_reason_values(self) -> np.ndarray:
        if self.errorReasons is not None:
            return np.asarray(self.errorReasons, dtype=object).reshape(64)
        return np.full(64, "", dtype=object)

    def pga_bypass_values(self) -> np.ndarray:
        if self.pgaBypass is not None:
            return np.asarray(self.pgaBypass, dtype=bool).reshape(64)
        return self.pga_values() == 0

    def row_mode_values(self) -> tuple[str, ...]:
        if self.rowModes is not None:
            return _profile_tuple(self.rowModes, allow_none=True)
        return (self.mode,) * 8

    def row_unit_values(self) -> tuple[str, ...]:
        if self.rowUnits is not None:
            return _string_tuple(self.rowUnits, self.unit)
        return tuple(_mode_unit_scale(mode)[0] if mode != "NONE" else "" for mode in self.row_mode_values())

    def row_scale_values(self) -> tuple[int | None, ...]:
        if self.rowScales is not None:
            values = tuple(None if value is None else int(value) for value in self.rowScales)
            if len(values) != 8:
                raise ValueError("rowScales must contain exactly 8 values")
            return values
        return tuple(_mode_unit_scale(mode)[1] if mode != "NONE" else None for mode in self.row_mode_values())

    def raw_fixed_values(self) -> np.ndarray:
        if self.rawFixed is not None:
            return np.asarray(self.rawFixed, dtype=np.float64).reshape(64)
        values = self.physical_values()
        factor = 10.0 ** int(self.scale)
        return np.where(np.isfinite(values), np.rint(values / factor), np.nan)

    def error_code_values(self) -> np.ndarray:
        if self.errorCodes is not None:
            return np.asarray(self.errorCodes, dtype=np.int16).reshape(64)
        return np.where(np.asarray(self.valid, dtype=bool).reshape(64), -1, 20).astype(np.int16)

    def pga_values(self) -> np.ndarray:
        return np.asarray(self.pga, dtype=np.int16).reshape(64) if self.pga is not None else np.full(64, -1, dtype=np.int16)


@dataclass(frozen=True)
class SessionModel:
    metadata: dict[str, Any]
    display: dict[str, Any]
    offsetsPf: np.ndarray
    currentMatrix: np.ndarray
    currentValidMask: np.ndarray
    frames: list[SessionFrame]
    rawLogs: list[dict[str, Any]]
    events: list[dict[str, Any]]

    @property
    def currentMatrixPf(self) -> np.ndarray:
        return self.currentMatrix


def session_model_from_payload(payload: dict[str, Any]) -> SessionModel:
    current = payload.get("currentMatrix") if isinstance(payload.get("currentMatrix"), dict) else {}
    current_values = _matrix_from_json(current.get("values") if current.get("values") is not None else current.get("correctedPf"))
    current_valid = _bool_matrix_from_json(current.get("valid") if current.get("valid") is not None else current.get("validMask"))
    offsets = _matrix_from_json(payload.get("offsetsPf"), default=0.0)
    frames = _frames_from_payload(payload, current_values, current_valid)
    return SessionModel(
        metadata={"schemaVersion": SESSION_SCHEMA_VERSION, **dict(payload.get("metadata") or {})},
        display=dict(payload.get("display") or {}),
        offsetsPf=offsets,
        currentMatrix=current_values,
        currentValidMask=current_valid,
        frames=frames,
        rawLogs=[row for row in payload.get("rawLogs", []) if isinstance(row, dict)],
        events=[row for row in payload.get("events", []) if isinstance(row, dict)],
    )


def _frames_from_payload(payload: dict[str, Any], current_values: np.ndarray, current_valid: np.ndarray) -> list[SessionFrame]:
    history_frames = payload.get("historyFrames")
    frames = [
        _frame_from_history_dict(index, frame)
        for index, frame in enumerate(history_frames or [])
        if isinstance(frame, dict)
    ]
    if frames:
        return frames
    metadata = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
    current = payload.get("currentMatrix") if isinstance(payload.get("currentMatrix"), dict) else {}
    mode = _mode_value(current.get("mode") or metadata.get("measurementMode") or "CAP")
    unit, scale = _mode_unit_scale(mode)
    return [
        SessionFrame(
            seq=_int_value(metadata.get("frameSeq"), 1),
            timeSeconds=0.0,
            rows=_rows_value(metadata.get("rows"), 8),
            valuesPf=current_values.reshape(64) if mode == "CAP" else np.full(64, np.nan),
            valid=current_valid.reshape(64),
            source="current",
            measurementMode=mode,
            unit=unit,
            scale=scale,
            physicalValues=current_values.reshape(64),
            rawFixed=_flat_numeric_matrix(current.get("rawFixed")),
            fresh=_flat_bool_matrix(current.get("fresh"), default=np.zeros(64, dtype=bool)),
            freshKnown=_flat_bool_matrix(
                current.get("freshKnown"),
                default=np.full(64, isinstance(current.get("fresh"), list), dtype=bool),
            ),
            expected=_flat_bool_matrix(current.get("expected"), default=np.zeros(64, dtype=bool)),
            acquired=_flat_bool_matrix(current.get("acquired"), default=np.zeros(64, dtype=bool)),
            expectedKnown=_flat_bool_matrix(
                current.get("expectedKnown"),
                default=np.full(64, isinstance(current.get("expected"), list), dtype=bool),
            ),
            acquiredKnown=_flat_bool_matrix(
                current.get("acquiredKnown"),
                default=np.full(64, isinstance(current.get("acquired"), list), dtype=bool),
            ),
            error=_flat_bool_matrix(current.get("error"), default=np.zeros(64, dtype=bool)),
            errorCodes=_flat_int_matrix(current.get("errorCodes"), -1),
            errorReasons=_flat_string_matrix(current.get("errorReasons"), ""),
            pga=_flat_int_matrix(current.get("pga"), -1),
            pgaBypass=_flat_bool_matrix(current.get("pgaBypass"), default=np.zeros(64, dtype=bool)),
            generation=_optional_int(current.get("generation")),
            requestId=_optional_int(current.get("requestId")),
            sessionId=str(metadata.get("sessionId") or ""),
            connectionGeneration=_int_value(current.get("connectionGeneration"), 0),
            bootId=_optional_int(current.get("bootId")),
            deviceTimestampUs=_optional_int(current.get("timestampUs")),
            frameKind=mode,
            rowModes=_optional_profile(current.get("modeByRow")),
            rowUnits=_optional_string_tuple(current.get("unitByRow")),
            rowScales=_optional_scale_tuple(current.get("scaleByRow")),
            rowsGeneration=_optional_int(current.get("rowsGeneration")),
            rowsRequestId=_optional_int(current.get("rowsRequestId")),
            profileGeneration=_optional_int(current.get("profileGeneration")),
            profileRequestId=_optional_int(current.get("profileRequestId")),
            wireRowProfile=_optional_string(current.get("wireRowProfile")),
            rail=dict(payload.get("rail") or {}),
            firmwareSession=str(current.get("firmwareSession") or metadata.get("firmwareSession") or ""),
            configRevision=_optional_int(
                current.get("configRevision") if current.get("configRevision") is not None else metadata.get("configRevision")
            ),
            boundarySeq=_optional_int(
                current.get("boundarySeq") if current.get("boundarySeq") is not None else metadata.get("boundarySeq")
            ),
        )
    ]


def _frame_from_history_dict(index: int, frame: dict[str, Any]) -> SessionFrame:
    mode = _mode_value(frame.get("frameKind") or frame.get("measurementMode") or frame.get("mode") or "CAP")
    unit, default_scale = _mode_unit_scale(mode)
    raw_values = frame.get("physicalValues")
    if raw_values is None:
        raw_values = frame.get("values")
    if raw_values is None:
        raw_values = frame.get("valuesPf")
    values = _flat_numeric_list(raw_values)
    valid = _flat_bool_list(frame.get("valid"), default=np.isfinite(values))
    fresh_present = isinstance(frame.get("fresh"), (list, tuple, np.ndarray))
    expected_present = isinstance(frame.get("expected"), (list, tuple, np.ndarray))
    acquired_present = isinstance(frame.get("acquired"), (list, tuple, np.ndarray))
    generation = _optional_int(frame.get("generation"))
    request_id = _optional_int(frame.get("requestId"))
    timestamp_us = _optional_int(frame.get("deviceTimestampUs"))
    time_seconds = _float_value(
        frame.get("timeSeconds"),
        float(timestamp_us) / 1_000_000.0 if timestamp_us is not None else float(index),
    )
    rail = frame.get("rail") if isinstance(frame.get("rail"), dict) else {
        ("bootId" if key == "railBootId" else key): frame.get(key)
        for key in (
            "railValid", "railFresh", "railAge", "avddUv", "avssUv", "railSpanUv",
            "railSource", "railReason", "railBootId",
        )
        if key in frame
    }
    return SessionFrame(
        seq=_int_value(frame.get("seq"), index + 1),
        timeSeconds=time_seconds,
        rows=_rows_value(frame.get("rows"), 8),
        valuesPf=values if mode == "CAP" else np.full(64, np.nan),
        valid=valid,
        source=str(frame.get("source") or "history"),
        measurementMode=mode,
        unit=str(frame.get("unit") or unit),
        scale=_int_value(frame.get("scale"), default_scale),
        physicalValues=values,
        rawFixed=_flat_numeric_list(frame.get("rawFixed")),
        fresh=_flat_bool_list(frame.get("fresh"), default=np.zeros(64, dtype=bool)),
        expected=_flat_bool_list(frame.get("expected"), default=np.zeros(64, dtype=bool)),
        acquired=_flat_bool_list(frame.get("acquired"), default=np.zeros(64, dtype=bool)),
        expectedKnown=_flat_bool_list(
            frame.get("expectedKnown"), default=np.full(64, expected_present, dtype=bool)
        ),
        acquiredKnown=_flat_bool_list(
            frame.get("acquiredKnown"), default=np.full(64, acquired_present, dtype=bool)
        ),
        freshKnown=_flat_bool_list(
            frame.get("freshKnown"), default=np.full(64, fresh_present, dtype=bool)
        ),
        error=_flat_bool_list(frame.get("error"), default=np.zeros(64, dtype=bool)),
        errorCodes=_flat_int_list(frame.get("errorCodes"), -1),
        errorReasons=_flat_string_list(frame.get("errorReasons"), ""),
        pga=_flat_int_list(frame.get("pga"), -1),
        pgaBypass=_flat_bool_list(frame.get("pgaBypass"), default=np.zeros(64, dtype=bool)),
        generation=generation,
        requestId=request_id,
        sessionId=str(frame.get("sessionId") or ""),
        connectionGeneration=_int_value(frame.get("connectionGeneration"), 0),
        bootId=_optional_int(frame.get("bootId")),
        deviceTimestampUs=timestamp_us,
        hostReceivedUtc=str(frame.get("hostReceivedUtc") or frame.get("hostTimestampUtc") or ""),
        hostWallTime=_optional_float(frame.get("hostWallTime")),
        hostReceivedMonotonicNs=_optional_int(
            frame.get("hostReceivedMonotonicNs")
            if frame.get("hostReceivedMonotonicNs") is not None
            else frame.get("hostMonotonicNs")
        ),
        frameKind=mode,
        rowsGeneration=_optional_int(frame.get("rowsGeneration")) if mode == "MIXED" or frame.get("rowsGeneration") is not None else (generation if mode == "CAP" else None),
        rowsRequestId=_optional_int(frame.get("rowsRequestId")) if mode == "MIXED" or frame.get("rowsRequestId") is not None else (request_id if mode == "CAP" else None),
        modeGeneration=_optional_int(frame.get("modeGeneration")) if frame.get("modeGeneration") is not None else (generation if mode in {"VOLT", "RES"} else None),
        modeRequestId=_optional_int(frame.get("modeRequestId")) if frame.get("modeRequestId") is not None else (request_id if mode in {"VOLT", "RES"} else None),
        profileGeneration=_optional_int(frame.get("profileGeneration")),
        profileRequestId=_optional_int(frame.get("profileRequestId")),
        configuredRowProfile=_optional_profile(frame.get("configuredRowProfile"), allow_none=False),
        wireRowProfile=_optional_string(frame.get("wireRowProfile")),
        rowModes=_optional_profile(frame.get("rowModes")),
        rowUnits=_optional_string_tuple(frame.get("rowUnits")),
        rowScales=_optional_scale_tuple(frame.get("rowScales")),
        rail=dict(rail),
        firmwareSession=str(frame.get("firmwareSession") or ""),
        configRevision=_optional_int(frame.get("configRevision")),
        boundarySeq=_optional_int(frame.get("boundarySeq")),
    )
