from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np

from sensorarray_app.domain.capacitance import expand_rows_to_matrix
from sensorarray_app.domain.config_identity import FirmwareConfigIdentity, FrameIdentity
from sensorarray_app.domain.models import CapacitanceFrame, MeasurementFrame, MixedMeasurementFrame, RailTelemetry
from sensorarray_app.store.history_store import MatrixHistoryStore
from sensorarray_app.store.matrix_snapshot import (
    MODE_PRESENTATION,
    MatrixSnapshot,
    _bool_matrix,
    _frame_mask64,
    _int_matrix,
    _normalize_mode,
    _object_matrix,
    _row_scales,
    _row_units,
)


@dataclass(frozen=True)
class PreparedMatrixCommit:
    snapshot: MatrixSnapshot
    values64: np.ndarray
    valid64: np.ndarray
    fresh64: np.ndarray
    raw_fixed64: np.ndarray
    error_codes64: np.ndarray
    pga64: np.ndarray
    frame: Any


def _identity_snapshot_fields(
    frame_identity: FrameIdentity | None,
    authority: FirmwareConfigIdentity | None,
    *,
    owner_token: str = "",
) -> dict[str, Any]:
    return {
        "firmwareSession": (frame_identity.session if frame_identity else (authority.sessionId if authority else "")),
        "configRevision": (frame_identity.revision if frame_identity else (authority.revision if authority else None)),
        "boundarySeq": (authority.appliedFrameBoundary if authority else None),
        "modeGeneration": (
            frame_identity.modeGeneration if frame_identity else (authority.modeGeneration if authority else None)
        ),
        "modeRequestId": (
            frame_identity.modeRequestId if frame_identity else (authority.modeRequestId if authority else None)
        ),
        "rowsGeneration": (
            frame_identity.rowsGeneration if frame_identity else (authority.rowsGeneration if authority else None)
        ),
        "rowsRequestId": (
            frame_identity.rowsRequestId if frame_identity else (authority.rowsRequestId if authority else None)
        ),
        "ownerToken": owner_token,
    }


def make_homogeneous_snapshot(
    *,
    mode: str,
    rows: int,
    seq: int,
    timestamp_us: int,
    values: np.ndarray,
    raw_pf: np.ndarray,
    raw_fixed: np.ndarray,
    valid: np.ndarray,
    fresh: np.ndarray,
    error_codes: np.ndarray,
    error_reasons: np.ndarray,
    pga: np.ndarray,
    session_generation: int,
    firmware_generation: int | None,
    request_id: int | None,
    source_transport: str,
    raw_header: str,
    raw_trailer: str,
    diagnostics: dict[str, Any],
    row_modes: tuple[str, ...],
    profile_generation: int | None,
    profile_request_id: int | None,
    explicit_error: np.ndarray | None = None,
    expected: np.ndarray | None = None,
    acquired: np.ndarray | None = None,
    acquisition_masks_known: bool = False,
    connection_generation: int = 0,
    boot_id: int | None = None,
    firmware_session: str = "",
    config_revision: int | None = None,
    boundary_seq: int | None = None,
    mode_generation: int | None = None,
    mode_request_id: int | None = None,
    rows_generation: int | None = None,
    rows_request_id: int | None = None,
    owner_token: str = "",
) -> MatrixSnapshot:
    normalized = _normalize_mode(mode)
    quantity, unit, scale, format_name = MODE_PRESENTATION[normalized]
    error_flat = np.asarray(explicit_error, dtype=bool).reshape(64) if explicit_error is not None else error_codes >= 0
    pga_flat = np.asarray(pga, dtype=np.int16).reshape(64)
    valid_flat = np.asarray(valid, dtype=bool).reshape(64)
    acquired_flat = np.asarray(acquired, dtype=bool).reshape(64) if acquired is not None else np.ones(64, dtype=bool)
    pga_bypass_flat = (pga_flat == 0) & valid_flat & (acquired_flat if acquisition_masks_known else True)
    return MatrixSnapshot(
        revision=0,
        mode=normalized,
        quantity=quantity,
        domain=quantity,
        activeRows=int(rows),
        seq=int(seq),
        timestampUs=int(timestamp_us),
        matrix=expand_rows_to_matrix(values, rows),
        rawPf=expand_rows_to_matrix(raw_pf, rows),
        correctedPf=expand_rows_to_matrix(values, rows) if normalized == "CAP" else np.full((8, 8), np.nan),
        rawFixed=expand_rows_to_matrix(raw_fixed, rows),
        valid=_bool_matrix(valid_flat, rows),
        fresh=_bool_matrix(fresh, rows),
        error=_bool_matrix(error_flat, rows),
        errorCodes=_int_matrix(error_codes, rows, -1),
        errorReasons=_object_matrix(error_reasons, rows, ""),
        pga=_int_matrix(pga_flat, rows, -1),
        pgaBypass=_bool_matrix(pga_bypass_flat, rows),
        unit=unit,
        scale=scale,
        format=format_name,
        sessionGeneration=int(session_generation),
        firmwareGeneration=firmware_generation,
        requestId=request_id,
        sourceTransport=str(source_transport),
        rawHeader=raw_header,
        rawTrailer=raw_trailer,
        diagnostics=dict(diagnostics),
        layout="HOMOGENEOUS",
        rowModes=row_modes,
        rowUnits=_row_units(row_modes),
        rowScales=_row_scales(row_modes),
        profileGeneration=profile_generation,
        profileRequestId=profile_request_id,
        expected=_bool_matrix(np.zeros(64, dtype=bool) if expected is None else expected, rows),
        acquired=_bool_matrix(np.zeros(64, dtype=bool) if acquired is None else acquired, rows),
        acquisitionMasksKnown=bool(acquisition_masks_known),
        connectionGeneration=int(connection_generation),
        bootId=boot_id,
        firmwareSession=firmware_session,
        configRevision=config_revision,
        boundarySeq=boundary_seq,
        modeGeneration=mode_generation,
        modeRequestId=mode_request_id,
        rowsGeneration=rows_generation,
        rowsRequestId=rows_request_id,
        ownerToken=owner_token,
    )


def prepare_capacitance_commit(
    frame: CapacitanceFrame,
    row_modes: tuple[str, ...],
    profile_generation: int | None,
    profile_request_id: int | None,
    *,
    authority: FirmwareConfigIdentity | None = None,
) -> PreparedMatrixCommit:
    values64 = np.full(64, np.nan, dtype=np.float64)
    raw_pf64 = np.full(64, np.nan, dtype=np.float64)
    raw_fixed64 = np.full(64, np.nan, dtype=np.float64)
    valid64 = np.zeros(64, dtype=bool)
    fresh64 = np.zeros(64, dtype=bool)
    expected64 = _frame_mask64(frame.expectedMask, frame.cells)
    acquired64 = _frame_mask64(frame.acquiredMask, frame.cells)
    values64[: frame.cells] = frame.correctedPfValues
    raw_pf64[: frame.cells] = frame.rawPfValues
    valid64[: frame.cells] = np.asarray(frame.validMask, dtype=bool)
    raw_fixed_values = np.asarray(frame.rawFixedValues, dtype=np.float64)
    raw_fixed64[: frame.cells] = np.where(valid64[: frame.cells], raw_fixed_values, np.nan)

    for row_index in range(frame.rows):
        row_bit = 1 << row_index
        row_fresh = bool(frame.rowFreshMask & row_bit)
        for col_index in range(8):
            device_mask = frame.primaryFreshMask if col_index < 4 else frame.secondaryFreshMask
            fresh64[row_index * 8 + col_index] = row_fresh and bool(device_mask & row_bit)

    error_codes64 = np.full(64, -1, dtype=np.int16)
    error_reasons64 = np.full(64, "", dtype=object)
    invalid_indices = np.flatnonzero(~valid64[: frame.cells])
    error_codes64[invalid_indices] = 20
    error_reasons64[invalid_indices] = "Invalid capacitance value"
    pga64 = np.full(64, -1, dtype=np.int16)
    id_fields = _identity_snapshot_fields(frame.identity, authority, owner_token=frame.ownerToken)
    snapshot = make_homogeneous_snapshot(
        mode="CAP",
        rows=frame.rows,
        seq=frame.seq,
        timestamp_us=frame.timestampUs,
        values=values64,
        raw_pf=raw_pf64,
        raw_fixed=raw_fixed64,
        valid=valid64,
        fresh=fresh64,
        error_codes=error_codes64,
        error_reasons=error_reasons64,
        pga=pga64,
        session_generation=frame.sessionGeneration,
        firmware_generation=frame.generation,
        request_id=frame.requestId,
        source_transport=frame.sourceTransport,
        raw_header=frame.rawHeader,
        raw_trailer=frame.rawTrailer,
        diagnostics={
            "rowFreshMask": frame.rowFreshMask,
            "primaryFreshMask": frame.primaryFreshMask,
            "secondaryFreshMask": frame.secondaryFreshMask,
            "badStaleCount": frame.badStaleCount,
            "badMixedCount": frame.badMixedCount,
            "badInvalidCount": frame.badInvalidCount,
            "acquisitionMasksKnown": frame.acquisitionMasksKnown,
        },
        row_modes=row_modes,
        profile_generation=(
            frame.identity.profileGeneration if frame.identity is not None else profile_generation
        ),
        profile_request_id=(
            frame.identity.profileRequestId if frame.identity is not None else profile_request_id
        ),
        expected=expected64,
        acquired=acquired64,
        acquisition_masks_known=frame.acquisitionMasksKnown,
        connection_generation=frame.connectionGeneration,
        boot_id=frame.bootId,
        firmware_session=id_fields["firmwareSession"],
        config_revision=id_fields["configRevision"],
        boundary_seq=id_fields["boundarySeq"],
        mode_generation=id_fields["modeGeneration"],
        mode_request_id=id_fields["modeRequestId"],
        rows_generation=id_fields["rowsGeneration"] if id_fields["rowsGeneration"] is not None else frame.generation,
        rows_request_id=id_fields["rowsRequestId"] if id_fields["rowsRequestId"] is not None else frame.requestId,
        owner_token=id_fields["ownerToken"],
    )
    return PreparedMatrixCommit(snapshot, values64, valid64, fresh64, raw_fixed64, error_codes64, pga64, frame)


def prepare_measurement_commit(
    frame: MeasurementFrame,
    row_modes: tuple[str, ...],
    profile_generation: int | None,
    profile_request_id: int | None,
    *,
    authority: FirmwareConfigIdentity | None = None,
) -> PreparedMatrixCommit:
    cells = int(frame.cells)
    values64 = np.full(64, np.nan, dtype=np.float64)
    raw_fixed64 = np.full(64, np.nan, dtype=np.float64)
    valid64 = np.zeros(64, dtype=bool)
    fresh64 = np.zeros(64, dtype=bool)
    error_mask64 = np.zeros(64, dtype=bool)
    expected64 = _frame_mask64(frame.expectedMask, cells)
    acquired64 = _frame_mask64(frame.acquiredMask, cells)
    error_codes64 = np.full(64, -1, dtype=np.int16)
    error_reasons64 = np.full(64, "", dtype=object)
    pga64 = np.full(64, -1, dtype=np.int16)

    physical = np.asarray(frame.physicalValues, dtype=np.float64).reshape(cells)
    raw = np.asarray(frame.rawFixedValues, dtype=np.float64).reshape(cells)
    parsed_valid = np.asarray(frame.validMask, dtype=bool).reshape(cells) & np.isfinite(physical)
    values64[:cells] = np.where(parsed_valid, physical, np.nan)
    raw_fixed64[:cells] = np.where(parsed_valid, raw, np.nan)
    valid64[:cells] = parsed_valid
    fresh64[:cells] = np.asarray(frame.freshMask, dtype=bool).reshape(cells)
    parsed_error_mask = np.asarray(frame.errorMask, dtype=bool).reshape(cells)
    parsed_error_codes = np.asarray(frame.errorCodes, dtype=np.int16).reshape(cells)
    parsed_error_reasons = np.asarray(frame.errorReasons, dtype=object).reshape(cells)
    error_mask64[:cells] = parsed_error_mask
    error_codes64[:cells] = np.where(parsed_error_mask, parsed_error_codes, -1)
    error_reasons64[:cells] = np.where(parsed_error_mask, parsed_error_reasons, "")
    pga64[:cells] = np.asarray(frame.pgaValues, dtype=np.int16).reshape(cells)

    diagnostics = {
        "reference": frame.reference,
        "railValid": frame.railValid,
        "railAgeFrames": frame.railAgeFrames,
        "avddUv": frame.avddUv,
        "avssUv": frame.avssUv,
        "matrixReferenceUv": frame.matrixReferenceUv,
        "referenceResistorOhms": frame.referenceResistorOhms,
        "durationUs": frame.durationUs,
        "transitionDurationUs": frame.transitionDurationUs,
        "gainChangeCount": frame.gainChangeCount,
        "overrangeCount": frame.overrangeCount,
        "autorangeAttemptCount": frame.autorangeAttemptCount,
        "autorangeFallbackCount": frame.autorangeFallbackCount,
        "recoveredRetryCount": frame.recoveredRetryCount,
        "drdyTimeoutCount": frame.drdyTimeoutCount,
        "staleCount": frame.staleCount,
        "spiErrorCount": frame.spiErrorCount,
        "badCellCount": frame.badCellCount,
    }
    id_fields = _identity_snapshot_fields(frame.identity, authority, owner_token=frame.ownerToken)
    snapshot = make_homogeneous_snapshot(
        mode=frame.mode,
        rows=frame.rows,
        seq=frame.seq,
        timestamp_us=frame.timestampUs,
        values=values64,
        raw_pf=np.full(64, np.nan),
        raw_fixed=raw_fixed64,
        valid=valid64,
        fresh=fresh64,
        error_codes=error_codes64,
        error_reasons=error_reasons64,
        pga=pga64,
        session_generation=frame.sessionGeneration,
        firmware_generation=frame.generation,
        request_id=frame.requestId,
        source_transport=frame.sourceTransport,
        raw_header=frame.rawHeader,
        raw_trailer=frame.rawTrailer,
        diagnostics=diagnostics,
        row_modes=row_modes,
        profile_generation=(
            frame.identity.profileGeneration if frame.identity is not None else profile_generation
        ),
        profile_request_id=(
            frame.identity.profileRequestId if frame.identity is not None else profile_request_id
        ),
        explicit_error=error_mask64,
        expected=expected64,
        acquired=acquired64,
        acquisition_masks_known=frame.acquisitionMasksKnown,
        connection_generation=frame.connectionGeneration,
        boot_id=frame.bootId,
        firmware_session=id_fields["firmwareSession"],
        config_revision=id_fields["configRevision"],
        boundary_seq=id_fields["boundarySeq"],
        mode_generation=id_fields["modeGeneration"] if id_fields["modeGeneration"] is not None else frame.generation,
        mode_request_id=id_fields["modeRequestId"] if id_fields["modeRequestId"] is not None else frame.requestId,
        rows_generation=id_fields["rowsGeneration"],
        rows_request_id=id_fields["rowsRequestId"],
        owner_token=id_fields["ownerToken"],
    )
    return PreparedMatrixCommit(snapshot, values64, valid64, fresh64, raw_fixed64, error_codes64, pga64, frame)


def prepare_mixed_commit(
    frame: MixedMeasurementFrame,
    profile: tuple[str, ...],
    *,
    authority: FirmwareConfigIdentity | None = None,
) -> PreparedMatrixCommit:
    rows = int(frame.rows)
    values64 = np.full(64, np.nan, dtype=np.float64)
    raw_fixed64 = np.full(64, np.nan, dtype=np.float64)
    raw_pf64 = np.full(64, np.nan, dtype=np.float64)
    valid64 = np.zeros(64, dtype=bool)
    fresh64 = np.zeros(64, dtype=bool)
    error64 = np.zeros(64, dtype=bool)
    expected64 = _frame_mask64(frame.expectedMask, frame.cells)
    acquired64 = _frame_mask64(frame.acquiredMask, frame.cells)
    error_codes64 = np.full(64, -1, dtype=np.int16)
    error_reasons64 = np.full(64, "", dtype=object)
    pga64 = np.full(64, -1, dtype=np.int16)
    row_units = list(_row_units(profile))
    row_scales = list(_row_scales(profile))

    for row_frame in frame.rowFrames:
        row_index = int(row_frame.row) - 1
        if not 0 <= row_index < rows:
            raise ValueError("mixed row identity is outside active ROWS")
        start = row_index * 8
        stop = start + 8
        physical = np.asarray(row_frame.physicalValues, dtype=np.float64).reshape(8)
        raw_fixed = np.asarray(row_frame.rawFixedValues, dtype=np.float64).reshape(8)
        valid = np.asarray(row_frame.validMask, dtype=bool).reshape(8) & np.isfinite(physical)
        fresh = np.asarray(row_frame.freshMask, dtype=bool).reshape(8)
        errors = np.asarray(row_frame.errorMask, dtype=bool).reshape(8)
        values64[start:stop] = np.where(valid, physical, np.nan)
        raw_fixed64[start:stop] = np.where(valid, raw_fixed, np.nan)
        valid64[start:stop] = valid
        fresh64[start:stop] = fresh
        error64[start:stop] = errors
        codes = np.asarray(row_frame.errorCodes, dtype=np.int16).reshape(8)
        error_codes64[start:stop] = np.where(errors, codes, -1)
        error_reasons64[start:stop] = np.where(
            errors,
            np.asarray(row_frame.errorReasons, dtype=object).reshape(8),
            "",
        )
        if row_frame.pgaValues is not None:
            pga64[start:stop] = np.asarray(row_frame.pgaValues, dtype=np.int16).reshape(8)
        if profile[row_index] == "CAP":
            raw_pf64[start:stop] = np.where(valid, raw_fixed * 1e-6, np.nan)
        row_units[row_index] = str(row_frame.unit)
        row_scales[row_index] = int(row_frame.scale)

    id_fields = _identity_snapshot_fields(frame.identity, authority, owner_token=frame.ownerToken)
    pga_bypass64 = (pga64 == 0) & valid64 & acquired64
    snapshot = MatrixSnapshot(
        revision=0,
        mode="MIXED",
        quantity=MODE_PRESENTATION[profile[0]][0],
        domain="row_specific",
        activeRows=rows,
        seq=int(frame.seq),
        timestampUs=int(frame.timestampUs),
        matrix=expand_rows_to_matrix(values64, rows),
        rawPf=expand_rows_to_matrix(raw_pf64, rows),
        correctedPf=np.where(
            np.asarray([mode == "CAP" for mode in profile], dtype=bool).reshape(8, 1),
            expand_rows_to_matrix(values64, rows),
            np.nan,
        ),
        rawFixed=expand_rows_to_matrix(raw_fixed64, rows),
        valid=_bool_matrix(valid64, rows),
        fresh=_bool_matrix(fresh64, rows),
        error=_bool_matrix(error64, rows),
        errorCodes=_int_matrix(error_codes64, rows, -1),
        errorReasons=_object_matrix(error_reasons64, rows, ""),
        pga=_int_matrix(pga64, rows, -1),
        pgaBypass=_bool_matrix(pga_bypass64, rows),
        unit="",
        scale=0,
        format="",
        sessionGeneration=int(frame.sessionGeneration),
        firmwareGeneration=int(frame.rowsGeneration),
        requestId=int(frame.rowsRequestId),
        sourceTransport=str(frame.sourceTransport),
        rawHeader=str(frame.rawHeader),
        rawTrailer=str(frame.rawTrailer),
        diagnostics={},
        layout="MIXED",
        rowModes=profile,
        rowUnits=tuple(row_units),
        rowScales=tuple(row_scales),
        profileGeneration=int(frame.profileGeneration),
        profileRequestId=int(frame.profileRequestId),
        expected=_bool_matrix(expected64, rows),
        acquired=_bool_matrix(acquired64, rows),
        acquisitionMasksKnown=True,
        connectionGeneration=frame.connectionGeneration,
        bootId=frame.bootId,
        firmwareSession=id_fields["firmwareSession"],
        configRevision=id_fields["configRevision"],
        boundarySeq=id_fields["boundarySeq"],
        modeGeneration=id_fields["modeGeneration"],
        modeRequestId=id_fields["modeRequestId"],
        rowsGeneration=int(frame.rowsGeneration),
        rowsRequestId=int(frame.rowsRequestId),
        ownerToken=id_fields["ownerToken"],
    )
    return PreparedMatrixCommit(snapshot, values64, valid64, fresh64, raw_fixed64, error_codes64, pga64, frame)


def append_committed_frame_to_history(
    history: MatrixHistoryStore,
    snapshot: MatrixSnapshot,
    values: np.ndarray,
    valid: np.ndarray,
    fresh: np.ndarray,
    raw_fixed: np.ndarray,
    error_codes: np.ndarray,
    pga: np.ndarray,
    frame: Any,
    *,
    rail: RailTelemetry | None = None,
) -> None:
    if isinstance(frame, MeasurementFrame):
        rail_valid = bool(frame.railValid)
        rail_fresh = bool(frame.railValid)
        rail_age = int(frame.railAgeFrames)
        avdd_uv: int | None = int(frame.avddUv)
        avss_uv: int | None = int(frame.avssUv)
        rail_span_uv: int | None = int(frame.avddUv) - int(frame.avssUv)
        rail_source = "frame"
        rail_reason = "ok" if frame.railValid else "rail_invalid"
    elif isinstance(frame, MixedMeasurementFrame) and rail is not None:
        if rail.bootId is None or snapshot.bootId is None or rail.bootId == snapshot.bootId:
            rail_valid = bool(rail.valid) if rail.valid is not None else False
            rail_fresh = bool(rail.fresh) if rail.fresh is not None else False
            rail_age = rail.age
            avdd_uv = rail.avddUv
            avss_uv = rail.avssUv
            rail_span_uv = rail.spanUv
            rail_source = rail.source
            rail_reason = rail.reason
        else:
            rail_valid = False
            rail_fresh = False
            rail_age = None
            avdd_uv = None
            avss_uv = None
            rail_span_uv = None
            rail_source = ""
            rail_reason = ""
    else:
        rail_valid = False
        rail_fresh = False
        rail_age = None
        avdd_uv = None
        avss_uv = None
        rail_span_uv = None
        rail_source = ""
        rail_reason = ""

    history.append(
        snapshot.seq or 0,
        (snapshot.timestampUs or 0) / 1_000_000.0,
        values,
        valid,
        snapshot.activeRows,
        mode=snapshot.mode,
        unit=snapshot.unit,
        source=snapshot.sourceTransport,
        scale=snapshot.scale,
        fresh=fresh,
        expected=np.asarray(snapshot.expected, dtype=bool).reshape(64),
        acquired=np.asarray(snapshot.acquired, dtype=bool).reshape(64),
        expected_known=snapshot.acquisitionMasksKnown,
        acquired_known=snapshot.acquisitionMasksKnown,
        fresh_known=frame is not None,
        error=np.asarray(snapshot.error, dtype=bool).reshape(64),
        raw_fixed=raw_fixed,
        error_codes=error_codes,
        error_reasons=np.asarray(snapshot.errorReasons, dtype=object).reshape(64),
        pga=pga,
        pga_bypass=np.asarray(snapshot.pgaBypass, dtype=bool).reshape(64),
        generation=snapshot.firmwareGeneration,
        request_id=snapshot.requestId,
        row_modes=snapshot.rowModes,
        row_units=snapshot.rowUnits,
        row_scales=snapshot.rowScales,
        connection_generation=snapshot.connectionGeneration,
        boot_id=snapshot.bootId,
        device_timestamp_us=snapshot.timestampUs,
        host_wall_time=getattr(frame, "receivedTime", None),
        host_monotonic_ns=getattr(frame, "receivedMonotonicNs", None),
        rows_generation=(
            int(frame.rowsGeneration)
            if isinstance(frame, MixedMeasurementFrame)
            else int(frame.generation)
            if isinstance(frame, CapacitanceFrame)
            else snapshot.rowsGeneration
        ),
        rows_request_id=(
            int(frame.rowsRequestId)
            if isinstance(frame, MixedMeasurementFrame)
            else int(frame.requestId)
            if isinstance(frame, CapacitanceFrame)
            else snapshot.rowsRequestId
        ),
        mode_generation=(
            int(frame.generation)
            if isinstance(frame, MeasurementFrame)
            else snapshot.modeGeneration
        ),
        mode_request_id=(
            int(frame.requestId)
            if isinstance(frame, MeasurementFrame)
            else snapshot.modeRequestId
        ),
        profile_generation=(
            int(frame.profileGeneration)
            if isinstance(frame, MixedMeasurementFrame)
            else snapshot.profileGeneration
        ),
        profile_request_id=(
            int(frame.profileRequestId)
            if isinstance(frame, MixedMeasurementFrame)
            else snapshot.profileRequestId
        ),
        wire_profile=frame.wireProfile if isinstance(frame, MixedMeasurementFrame) else None,
        rail_valid=rail_valid,
        rail_fresh=rail_fresh,
        rail_age=rail_age,
        avdd_uv=avdd_uv,
        avss_uv=avss_uv,
        rail_span_uv=rail_span_uv,
        rail_boot_id=snapshot.bootId if isinstance(frame, MeasurementFrame) else (rail.bootId if rail is not None else None),
        rail_source=rail_source,
        rail_reason=rail_reason,
        firmware_session=snapshot.firmwareSession,
        config_revision=snapshot.configRevision,
        boundary_seq=snapshot.boundarySeq,
        owner_token=snapshot.ownerToken,
    )
