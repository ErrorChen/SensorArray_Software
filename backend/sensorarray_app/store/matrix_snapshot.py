from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np


MODE_PRESENTATION: dict[str, tuple[str, str, int, str]] = {
    "CAP": ("capacitance", "pF", -6, "pf6"),
    "VOLT": ("voltage", "V", -6, "uv-x"),
    "RES": ("resistance", "ohm", -3, "mohm-x"),
}


@dataclass(frozen=True)
class MatrixSnapshot:
    revision: int
    mode: str
    quantity: str
    domain: str
    activeRows: int
    seq: int | None
    timestampUs: int | None
    matrix: np.ndarray
    rawPf: np.ndarray
    correctedPf: np.ndarray
    rawFixed: np.ndarray
    valid: np.ndarray
    fresh: np.ndarray
    error: np.ndarray
    errorCodes: np.ndarray
    errorReasons: np.ndarray
    pga: np.ndarray
    pgaBypass: np.ndarray
    unit: str
    scale: int
    format: str
    sessionGeneration: int
    firmwareGeneration: int | None
    requestId: int | None
    sourceTransport: str
    rawHeader: str = ""
    rawTrailer: str = ""
    diagnostics: dict[str, Any] = field(default_factory=dict)
    layout: str = "HOMOGENEOUS"
    rowModes: tuple[str, ...] = ("CAP",) * 8
    rowUnits: tuple[str, ...] = ("pF",) * 8
    rowScales: tuple[int, ...] = (-6,) * 8
    profileGeneration: int | None = None
    profileRequestId: int | None = None
    capValues: np.ndarray = field(default_factory=lambda: np.full((8, 8), np.nan))
    voltValues: np.ndarray = field(default_factory=lambda: np.full((8, 8), np.nan))
    resValues: np.ndarray = field(default_factory=lambda: np.full((8, 8), np.nan))
    expected: np.ndarray = field(default_factory=lambda: np.zeros((8, 8), dtype=bool))
    acquired: np.ndarray = field(default_factory=lambda: np.zeros((8, 8), dtype=bool))
    acquisitionMasksKnown: bool = False
    connectionGeneration: int = 0
    bootId: int | None = None
    quarantinedReason: str = ""
    firmwareSession: str = ""
    configRevision: int | None = None
    boundarySeq: int | None = None
    modeGeneration: int | None = None
    modeRequestId: int | None = None
    rowsGeneration: int | None = None
    rowsRequestId: int | None = None
    ownerToken: str = ""


def clone_matrix_snapshot(source: MatrixSnapshot) -> MatrixSnapshot:
    return MatrixSnapshot(
        revision=source.revision,
        mode=source.mode,
        quantity=source.quantity,
        domain=source.domain,
        activeRows=source.activeRows,
        seq=source.seq,
        timestampUs=source.timestampUs,
        matrix=source.matrix.copy(),
        rawPf=source.rawPf.copy(),
        correctedPf=source.correctedPf.copy(),
        rawFixed=source.rawFixed.copy(),
        valid=source.valid.copy(),
        fresh=source.fresh.copy(),
        error=source.error.copy(),
        errorCodes=source.errorCodes.copy(),
        errorReasons=source.errorReasons.copy(),
        pga=source.pga.copy(),
        pgaBypass=source.pgaBypass.copy(),
        unit=source.unit,
        scale=source.scale,
        format=source.format,
        sessionGeneration=source.sessionGeneration,
        firmwareGeneration=source.firmwareGeneration,
        requestId=source.requestId,
        sourceTransport=source.sourceTransport,
        rawHeader=source.rawHeader,
        rawTrailer=source.rawTrailer,
        diagnostics=dict(source.diagnostics),
        layout=source.layout,
        rowModes=tuple(source.rowModes),
        rowUnits=tuple(source.rowUnits),
        rowScales=tuple(source.rowScales),
        profileGeneration=source.profileGeneration,
        profileRequestId=source.profileRequestId,
        capValues=source.capValues.copy(),
        voltValues=source.voltValues.copy(),
        resValues=source.resValues.copy(),
        expected=source.expected.copy(),
        acquired=source.acquired.copy(),
        acquisitionMasksKnown=source.acquisitionMasksKnown,
        connectionGeneration=source.connectionGeneration,
        bootId=source.bootId,
        quarantinedReason=source.quarantinedReason,
        firmwareSession=source.firmwareSession,
        configRevision=source.configRevision,
        boundarySeq=source.boundarySeq,
        modeGeneration=source.modeGeneration,
        modeRequestId=source.modeRequestId,
        rowsGeneration=source.rowsGeneration,
        rowsRequestId=source.rowsRequestId,
        ownerToken=source.ownerToken,
    )


def build_empty_snapshot(
    *,
    revision: int,
    applied_mode: str,
    active_rows: int,
    gate_generation: int | None,
    gate_request_id: int | None,
    row_modes: tuple[str, ...],
    profile_generation: int | None,
    profile_request_id: int | None,
    domain_values: dict[str, np.ndarray],
    connection_generation: int,
    boot_id: int | None,
    quarantined_reason: str,
    firmware_session: str = "",
    config_revision: int | None = None,
    boundary_seq: int | None = None,
    rows_generation: int | None = None,
    rows_request_id: int | None = None,
    owner_token: str = "",
) -> MatrixSnapshot:
    mixed = len(set(row_modes)) > 1
    compatibility_mode = row_modes[0] if mixed else applied_mode
    quantity, unit, scale, format_name = MODE_PRESENTATION[compatibility_mode]
    return MatrixSnapshot(
        revision=revision,
        mode="MIXED" if mixed else applied_mode,
        quantity=quantity,
        domain="row_specific" if mixed else quantity,
        activeRows=active_rows,
        seq=None,
        timestampUs=None,
        matrix=np.full((8, 8), np.nan),
        rawPf=np.full((8, 8), np.nan),
        correctedPf=np.full((8, 8), np.nan),
        rawFixed=np.full((8, 8), np.nan),
        valid=np.zeros((8, 8), dtype=bool),
        fresh=np.zeros((8, 8), dtype=bool),
        error=np.zeros((8, 8), dtype=bool),
        errorCodes=np.full((8, 8), -1, dtype=np.int16),
        errorReasons=np.full((8, 8), "", dtype=object),
        pga=np.full((8, 8), -1, dtype=np.int16),
        pgaBypass=np.zeros((8, 8), dtype=bool),
        unit="" if mixed else unit,
        scale=0 if mixed else scale,
        format="" if mixed else format_name,
        sessionGeneration=0,
        firmwareGeneration=gate_generation,
        requestId=gate_request_id,
        sourceTransport="",
        diagnostics={},
        layout="MIXED" if mixed else "HOMOGENEOUS",
        rowModes=row_modes,
        rowUnits=_row_units(row_modes),
        rowScales=_row_scales(row_modes),
        profileGeneration=profile_generation,
        profileRequestId=profile_request_id,
        capValues=domain_values["CAP"].copy(),
        voltValues=domain_values["VOLT"].copy(),
        resValues=domain_values["RES"].copy(),
        connectionGeneration=connection_generation,
        bootId=boot_id,
        quarantinedReason=quarantined_reason,
        firmwareSession=firmware_session,
        configRevision=config_revision,
        boundarySeq=boundary_seq,
        modeGeneration=gate_generation,
        modeRequestId=gate_request_id,
        rowsGeneration=rows_generation,
        rowsRequestId=rows_request_id,
        ownerToken=owner_token,
    )


def _normalize_mode(mode: str) -> str:
    normalized = str(mode).strip().upper()
    aliases = {"CAPACITANCE": "CAP", "VOLTAGE": "VOLT", "RESISTANCE": "RES"}
    normalized = aliases.get(normalized, normalized)
    if normalized not in MODE_PRESENTATION:
        raise ValueError("measurement mode must be CAP, VOLT, or RES")
    return normalized


def _normalize_row_modes(modes: Any) -> tuple[str, ...]:
    if isinstance(modes, str):
        compact = modes.strip().upper()
        if len(compact) != 8 or not set(compact) <= {"C", "V", "R"}:
            raise ValueError("row modes must contain exactly 8 CAP, VOLT, or RES entries")
        modes = tuple({"C": "CAP", "V": "VOLT", "R": "RES"}[value] for value in compact)
    try:
        normalized = tuple(_normalize_mode(str(mode)) for mode in modes)
    except TypeError as exc:
        raise ValueError("row modes must contain exactly 8 CAP, VOLT, or RES entries") from exc
    if len(normalized) != 8:
        raise ValueError("row modes must contain exactly 8 CAP, VOLT, or RES entries")
    return normalized


def _row_units(modes: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(MODE_PRESENTATION[mode][1] for mode in modes)


def _row_scales(modes: tuple[str, ...]) -> tuple[int, ...]:
    return tuple(MODE_PRESENTATION[mode][2] for mode in modes)


def _bool_matrix(values: np.ndarray, rows: int) -> np.ndarray:
    matrix = np.zeros((8, 8), dtype=bool)
    matrix[:rows, :] = np.asarray(values, dtype=bool).reshape(64)[: rows * 8].reshape(rows, 8)
    return matrix


def _frame_mask64(values: np.ndarray, cells: int) -> np.ndarray:
    output = np.zeros(64, dtype=bool)
    source = np.asarray(values, dtype=bool).reshape(-1)
    if source.size:
        output[: min(int(cells), source.size)] = source[: min(int(cells), source.size)]
    return output


def _int_matrix(values: np.ndarray, rows: int, fill: int) -> np.ndarray:
    matrix = np.full((8, 8), fill, dtype=np.int16)
    matrix[:rows, :] = np.asarray(values, dtype=np.int16).reshape(64)[: rows * 8].reshape(rows, 8)
    return matrix


def _object_matrix(values: np.ndarray, rows: int, fill: str) -> np.ndarray:
    matrix = np.full((8, 8), fill, dtype=object)
    matrix[:rows, :] = np.asarray(values, dtype=object).reshape(64)[: rows * 8].reshape(rows, 8)
    return matrix
