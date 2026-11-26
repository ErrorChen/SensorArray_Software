from __future__ import annotations

import numpy as np

from .coercion import (
    _configured_profile_wire,
    _int_value,
    _mode_unit_scale,
    _profile_tuple,
)
from .models import SessionFrame


def frames_to_measurement_ascii_bytes(frames: list[SessionFrame]) -> bytes:
    from sensorarray_app.constants import CAP_FIXED_SCALE, CAP_INVALID_SENTINEL, FDC_CIRCUIT_OFFSET_PF
    from sensorarray_app.protocol.crc import crc32_reflected

    out = bytearray()
    previous_mode: str | None = None
    previous_rows: int | None = None
    previous_profile: tuple[str, ...] | None = None
    for frame in frames:
        rows = max(1, min(8, int(frame.rows)))
        cells = rows * 8
        mode = frame.mode
        values = frame.physical_values()
        valid = np.asarray(frame.valid, dtype=bool).reshape(64)
        fresh = frame.fresh_values()
        expected, acquired = _wire_acquisition_masks(frame, cells)
        fresh &= acquired
        raw_fixed = frame.raw_fixed_values()
        error_codes = frame.error_code_values()
        generation = int(frame.generation if frame.generation is not None else 1)
        request_id = int(frame.requestId if frame.requestId is not None else 1)
        timestamp_us = int(
            frame.deviceTimestampUs
            if frame.deviceTimestampUs is not None
            else float(frame.timeSeconds) * 1_000_000
        )
        configured_profile = frame.configuredRowProfile or tuple(
            row_mode if row_mode != "NONE" else "CAP" for row_mode in frame.row_mode_values()
        )
        if previous_rows is not None and rows != previous_rows:
            rows_gen = int(frame.rowsGeneration if frame.rowsGeneration is not None else generation)
            rows_rid = int(frame.rowsRequestId if frame.rowsRequestId is not None else request_id)
            # Geometry is independently transactional. Reconstruct the RAPP
            # boundary too, otherwise a replayed ROWS change can leave the
            # authoritative store gate at the previous geometry.
            out.extend(
                f"RCMD,id={rows_rid},old={previous_rows},req={rows},generation={rows_gen},status=accepted\n".encode(
                    "ascii"
                )
            )
            out.extend(
                f"RAPP,id={rows_rid},seq={int(frame.seq)},old={previous_rows},new={rows},"
                f"gen={rows_gen},status=applied\n".encode("ascii")
            )
        if previous_mode is not None and mode != previous_mode and mode != "MIXED" and previous_mode != "MIXED":
            mode_gen = int(frame.modeGeneration if frame.modeGeneration is not None else generation)
            mode_rid = int(frame.modeRequestId if frame.modeRequestId is not None else request_id)
            # A homogeneous quantity change is a MODE=set-all transaction.
            # Its derived configured profile also changes, but that must not
            # be misreported as an independent ROWMODES transaction.
            out.extend(
                f"MACK,id={mode_rid},old={previous_mode},new={mode},state=accepted\n".encode("ascii")
            )
            out.extend(
                f"MAPP,id={mode_rid},gen={mode_gen},old={previous_mode},new={mode},"
                f"seq={int(frame.seq)},state=applied,transitionUs=0\n".encode("ascii")
            )
        elif previous_profile is not None and configured_profile != previous_profile:
            profile_generation = int(frame.profileGeneration if frame.profileGeneration is not None else generation)
            profile_request_id = int(frame.profileRequestId if frame.profileRequestId is not None else request_id)
            old_wire = _configured_profile_wire(previous_profile)
            new_wire = _configured_profile_wire(configured_profile)
            out.extend(
                f"RMACK,id={profile_request_id},old={old_wire},new={new_wire},state=accepted\n".encode("ascii")
            )
            out.extend(
                f"RMAPP,id={profile_request_id},gen={profile_generation},seq={int(frame.seq)},"
                f"profile={new_wire},state=applied\n".encode("ascii")
            )
        has_v2_identity = bool(frame.firmwareSession) and frame.configRevision is not None and int(frame.configRevision) > 0
        v2_boot_id = int(frame.bootId if frame.bootId is not None else 0)
        mode_gen = int(frame.modeGeneration if frame.modeGeneration is not None else generation)
        mode_rid = int(frame.modeRequestId if frame.modeRequestId is not None else request_id)
        rows_gen = int(frame.rowsGeneration if frame.rowsGeneration is not None else generation)
        rows_rid = int(frame.rowsRequestId if frame.rowsRequestId is not None else request_id)
        prof_gen = int(frame.profileGeneration if frame.profileGeneration is not None else generation)
        prof_rid = int(frame.profileRequestId if frame.profileRequestId is not None else request_id)
        v2_header_suffix = (
            f",session={frame.firmwareSession},bootId={v2_boot_id},rev={int(frame.configRevision)},"
            f"mgen={mode_gen},mrid={mode_rid},rgen={rows_gen},rrid={rows_rid},pgen={prof_gen},prid={prof_rid}"
            if has_v2_identity
            else ""
        )
        v2_trailer_suffix = (
            f",session={frame.firmwareSession},bootId={v2_boot_id},rev={int(frame.configRevision)}"
            if has_v2_identity
            else ""
        )
        if mode == "CAP":
            fixed: list[int] = []
            for index in range(cells):
                value = values[index]
                if not bool(valid[index]) or not np.isfinite(value):
                    fixed.append(CAP_INVALID_SENTINEL)
                elif np.isfinite(raw_fixed[index]):
                    fixed.append(int(raw_fixed[index]))
                else:
                    fixed.append(int(round((float(value) + FDC_CIRCUIT_OFFSET_PF) * CAP_FIXED_SCALE)))
            # CAP freshness is a row/device acquisition property independent
            # of whether a particular cell converted to a valid capacitance.
            # Folding validity into this mask would incorrectly make every
            # cell in a row stale after round-tripping one invalid cell.
            primary_mask = _device_row_mask(fresh, rows, 0, 4)
            secondary_mask = _device_row_mask(fresh, rows, 4, 8)
            row_mask = primary_mask | secondary_mask
            header = (
                f"C,seq={int(frame.seq)},ts={timestamp_us},rows={rows},cells={cells},gen={rows_gen},rid={rows_rid},"
                f"rf={row_mask:02X},pf={primary_mask:02X},sf={secondary_mask:02X},"
                f"expected={_bit_mask(expected, cells):016X},acquired={_bit_mask(acquired, cells):016X},"
                f"bad=0/0/{int((~valid[:cells]).sum())},fmt=pf6,n={cells}{v2_header_suffix}\n"
            ).encode("ascii")
            body = bytearray(header)
            for line_index, start in enumerate(range(0, cells, 16)):
                body.extend(f"D{line_index},{','.join(str(value) for value in fixed[start:start + 16])}\n".encode("ascii"))
            trailer_identity = f"gen={rows_gen},rid={rows_rid}{v2_trailer_suffix}"
        elif mode in {"VOLT", "RES"}:
            unit = "V" if mode == "VOLT" else "ohm"
            scale = -6 if mode == "VOLT" else -3
            format_name = "uv-x" if mode == "VOLT" else "mohm-x"
            valid_mask = _bit_mask(valid, cells)
            fresh_mask = _bit_mask(fresh, cells)
            wire_error = (~valid) | (~np.isfinite(raw_fixed)) | (error_codes >= 0)
            error_mask = _bit_mask(wire_error, cells)
            reference = "AVDD_AVSS" if mode == "VOLT" else "INTREF"
            rail = frame.rail or {}
            rail_valid = int(bool(rail.get("railValid", False)))
            rail_age = _int_value(rail.get("railAge"), 0)
            avdd = _int_value(rail.get("avddUv") if rail.get("avddUv") is not None else rail.get("avdd"), 0)
            avss = _int_value(rail.get("avssUv") if rail.get("avssUv") is not None else rail.get("avss"), 0)
            mode_generation = int(frame.modeGeneration if frame.modeGeneration is not None else generation)
            mode_request_id = int(frame.modeRequestId if frame.modeRequestId is not None else request_id)
            header = (
                f"{'V' if mode == 'VOLT' else 'R'},seq={int(frame.seq)},ts={timestamp_us},rows={rows},cells={cells},"
                f"gen={mode_generation},rid={mode_request_id},mode={mode},unit={unit},scale={scale},valid={valid_mask:016X},"
                f"fresh={fresh_mask:016X},error={error_mask:016X},expected={_bit_mask(expected, cells):016X},"
                f"acquired={_bit_mask(acquired, cells):016X},ref={reference},rail={rail_valid},age={rail_age},avdd={avdd},avss={avss},"
                f"vexc=0,rref=0,dur=0,tr=0,gc=0,ov=0,aa=0,fb=0,ir=0,to=0,st=0,spi=0,fmt={format_name},"
                f"n={cells},bad={int((~valid[:cells]).sum())}{v2_header_suffix}\n"
            ).encode("ascii")
            body = bytearray(header)
            for line_index, start in enumerate(range(0, cells, 16)):
                tokens: list[str] = []
                for index in range(start, min(start + 16, cells)):
                    if not bool(valid[index]) or not np.isfinite(raw_fixed[index]) or int(error_codes[index]) >= 0:
                        code = int(error_codes[index]) if int(error_codes[index]) >= 0 else 20
                        tokens.append(f"X{code & 0xFF:02X}")
                    else:
                        tokens.append(str(int(raw_fixed[index])))
                body.extend(f"D{line_index},{','.join(tokens)}\n".encode("ascii"))
            pga = frame.pga_values()
            for line_index, start in enumerate(range(0, cells, 16)):
                packed = "".join(f"{(int(pga[index]) if int(pga[index]) in {0, 1, 2, 4, 8, 16, 32} else 1):02X}" for index in range(start, min(start + 16, cells)))
                body.extend(f"P{line_index},{packed}\n".encode("ascii"))
            trailer_identity = f"gen={mode_generation},rid={mode_request_id}{v2_trailer_suffix}"
        else:
            rows_generation = int(frame.rowsGeneration if frame.rowsGeneration is not None else generation)
            rows_request_id = int(frame.rowsRequestId if frame.rowsRequestId is not None else request_id)
            profile_generation = int(frame.profileGeneration if frame.profileGeneration is not None else generation)
            profile_request_id = int(frame.profileRequestId if frame.profileRequestId is not None else request_id)
            wire_profile = frame.wireRowProfile or _mixed_wire_profile(frame.row_mode_values(), rows)
            row_modes = frame.row_mode_values()
            row_units = frame.row_unit_values()
            row_scales = frame.row_scale_values()
            header = (
                f"M,seq={int(frame.seq)},ts={timestamp_us},rows={rows},cells={cells},rgen={rows_generation},"
                f"rrid={rows_request_id},pgen={profile_generation},prid={profile_request_id},profile={wire_profile},"
                f"expected={_bit_mask(expected, cells):016X},acquired={_bit_mask(acquired, cells):016X},fmt=mix1{v2_header_suffix}\n"
            ).encode("ascii")
            body = bytearray(header)
            wire_error = (~valid) | (~np.isfinite(raw_fixed)) | (error_codes >= 0) | frame.error_values()
            for row_index in range(rows):
                start = row_index * 8
                row_mode = row_modes[row_index]
                if row_mode not in {"CAP", "VOLT", "RES"}:
                    raise ValueError(f"active Mixed row {row_index + 1} has no physical mode")
                required_unit, required_scale = _mode_unit_scale(row_mode)
                if (row_units[row_index], row_scales[row_index]) != (required_unit, required_scale):
                    raise ValueError(f"Mixed row {row_index + 1} unit/scale disagrees with mode")
                fmt = {"CAP": "pf6", "VOLT": "uv-x", "RES": "mohm-x"}[row_mode]
                row_valid = _bit_mask(valid[start : start + 8], 8)
                row_fresh = _bit_mask(fresh[start : start + 8], 8)
                row_error = _bit_mask(wire_error[start : start + 8], 8)
                row_expected = _bit_mask(expected[start : start + 8], 8)
                row_acquired = _bit_mask(acquired[start : start + 8], 8)
                tokens: list[str] = []
                for cell_index in range(start, start + 8):
                    if bool(wire_error[cell_index]):
                        code = int(error_codes[cell_index]) if int(error_codes[cell_index]) >= 0 else 0x14
                        tokens.append(f"X{code & 0xFF:02X}")
                    else:
                        tokens.append(str(int(raw_fixed[cell_index])))
                body.extend(
                    (
                        f"MR,s={row_index + 1},m={row_mode},unit={required_unit},scale={required_scale},"
                        f"expected={row_expected:02X},acquired={row_acquired:02X},valid={row_valid:02X},"
                        f"fresh={row_fresh:02X},error={row_error:02X},fmt={fmt},D={','.join(tokens)}\n"
                    ).encode("ascii")
                )
            trailer_identity = (
                f"rgen={rows_generation},rrid={rows_request_id},pgen={profile_generation},prid={profile_request_id}{v2_trailer_suffix}"
            )
        crc = crc32_reflected(bytes(body))
        body.extend(f"K,seq={int(frame.seq)},{trailer_identity},crc={crc:08X}\n".encode("ascii"))
        out.extend(body)
        previous_mode = mode
        previous_rows = rows
        previous_profile = configured_profile
    return bytes(out)


def frames_to_cap_ascii_bytes(frames: list[SessionFrame]) -> bytes:
    """Compatibility name retained; modern frames are emitted as C/V/R."""

    return frames_to_measurement_ascii_bytes(frames)


def _bit_mask(values: np.ndarray, cells: int) -> int:
    mask = 0
    flat = np.asarray(values, dtype=bool).reshape(-1)
    if flat.size < cells:
        raise ValueError(f"bit mask needs {cells} values, got {flat.size}")
    for index, value in enumerate(flat[:cells]):
        if value:
            mask |= 1 << index
    return mask


def _device_row_mask(values: np.ndarray, rows: int, column_start: int, column_end: int) -> int:
    """Return a conservative CAP freshness mask for one four-channel FDC.

    Invalid values do not affect freshness.  Live CAP exports always contain
    one common bit for the four cells; requiring all four also avoids turning
    an unrepresentable hand-authored partial group into falsely fresh data.
    """

    mask = 0
    cells = np.asarray(values, dtype=bool).reshape(64)
    for row_index in range(rows):
        start = row_index * 8 + column_start
        end = row_index * 8 + column_end
        if bool(cells[start:end].all()):
            mask |= 1 << row_index
    return mask


def _wire_acquisition_masks(frame: SessionFrame, cells: int) -> tuple[np.ndarray, np.ndarray]:
    expected = frame.expected_values()
    acquired = frame.acquired_values()
    expected_known = frame.expected_known_values()
    acquired_known = frame.acquired_known_values()
    valid = np.asarray(frame.valid, dtype=bool).reshape(64)
    fresh = frame.fresh_values()
    wire_acquired = np.where(acquired_known, acquired, valid | fresh)
    wire_expected = np.where(expected_known, expected, wire_acquired)
    # Acquired implies expected in the 8045 contract. If a legacy migration
    # knows acquisition (or validity/freshness) without the expected bit, this
    # implication is factual and keeps valid <= acquired <= expected consistent.
    wire_expected |= wire_acquired
    active = np.zeros(64, dtype=bool)
    active[:cells] = True
    return wire_expected & active, wire_acquired & active


def _mixed_wire_profile(row_modes: tuple[str, ...], rows: int) -> str:
    normalized = _profile_tuple(row_modes, allow_none=True)
    chars = {"CAP": "C", "VOLT": "V", "RES": "R", "NONE": "N"}
    profile = tuple(normalized[index] if index < rows else "NONE" for index in range(8))
    if any(profile[index] == "NONE" for index in range(rows)):
        raise ValueError("active Mixed rows cannot use NONE")
    return "".join(chars[mode] for mode in profile)
