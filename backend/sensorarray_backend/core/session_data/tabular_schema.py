from __future__ import annotations

import csv
import io
from datetime import datetime, timezone
from typing import Any, Iterable

import numpy as np

from .coercion import (
    SESSION_SCHEMA_VERSION,
    _blank_nan,
    _blank_optional,
    _bool_value,
    _cell_label,
    _col_index,
    _float_value,
    _int_value,
    _json_number,
    _json_text,
    _mode_unit_scale,
    _mode_value,
    _optional_int,
    _optional_profile,
    _optional_string,
    _profile_text,
    _rail_value,
    _row_index,
    _rows_value,
    _string_value,
)
from .models import SessionFrame

FRAME_METADATA_COLUMNS = [
    "frameIndex", "sessionId", "bootId", "connectionGeneration", "deviceTimestampUs",
    "hostTimestampUtc", "hostMonotonicNs", "seq", "rows", "frameKind", "rowsGeneration",
    "rowsRequestId", "modeGeneration", "modeRequestId", "profileGeneration", "profileRequestId",
    "configuredRowProfile", "wireRowProfile", "railValid", "railFresh", "railAge", "avdd",
    "avss", "railSpan", "railSource", "railReason", "source",
    "firmwareSession", "configRevision", "boundarySeq", "railBootId",
]

WIDE_IDENTITY_COLUMNS = [
    "schemaVersion", "frameIndex", "sessionId", "bootId", "connectionGeneration",
    "deviceTimestampUs", "hostTimestampUtc", "hostMonotonicNs", "seq", "rows", "frameKind",
    "firmwareSession", "configRevision", "boundarySeq",
]


def _derived_voltage_values(frame: SessionFrame) -> tuple[np.ndarray, np.ndarray]:
    relative = np.full(64, np.nan, dtype=np.float64)
    normalised = np.full(64, np.nan, dtype=np.float64)
    rail = frame.rail or {}
    avdd = _optional_int(rail.get("avddUv") if rail.get("avddUv") is not None else rail.get("avdd"))
    avss = _optional_int(rail.get("avssUv") if rail.get("avssUv") is not None else rail.get("avss"))
    rail_boot = _optional_int(rail.get("bootId"))
    same_boot = frame.bootId is not None and rail_boot == frame.bootId
    usable_rail = bool(
        same_boot
        and rail.get("railValid")
        and rail.get("railFresh")
        and avdd is not None
        and avss is not None
        and avdd > avss
    )
    if not usable_rail:
        return relative, normalised
    values = frame.physical_values()
    valid = np.asarray(frame.valid, dtype=bool).reshape(64)
    fresh = frame.fresh_values()
    row_modes = frame.row_mode_values()
    for index, value in enumerate(values):
        if row_modes[index // 8] != "VOLT" or not valid[index] or not fresh[index] or not np.isfinite(value):
            continue
        relative[index] = float(value) - float(avss) * 1e-6
        normalised[index] = relative[index] / ((float(avdd) - float(avss)) * 1e-6)
    return relative, normalised


def _rows_to_frames(rows: Iterable[dict[str, Any]]) -> list[SessionFrame]:
    groups: dict[int, dict[str, Any]] = {}
    for row in rows:
        frame_index = _int_value(row.get("frameIndex"), 0)
        frame_mode = _mode_value(row.get("measurementMode") or row.get("frameKind") or row.get("mode") or "CAP")
        cell_mode = str(row.get("mode") or (frame_mode if frame_mode != "MIXED" else "NONE")).strip().upper()
        cell_mode = {"C": "CAP", "V": "VOLT", "R": "RES", "N": "NONE"}.get(cell_mode, cell_mode)
        if cell_mode not in {"CAP", "VOLT", "RES", "NONE"}:
            raise ValueError(f"unsupported cell mode: {cell_mode}")
        unit, default_scale = _mode_unit_scale(cell_mode if cell_mode != "NONE" else "MIXED")
        group = groups.setdefault(
            frame_index,
            {
                "seq": _int_value(row.get("seq"), frame_index + 1), "time": _float_value(row.get("timeSeconds"), float(frame_index)),
                "rows": _rows_value(row.get("rows"), 8), "mode": frame_mode, "unit": str(row.get("unit") or unit),
                "scale": _int_value(row.get("scale"), default_scale), "source": str(row.get("source") or "import"),
                "values": np.full(64, np.nan), "raw": np.full(64, np.nan), "valid": np.zeros(64, dtype=bool),
                "fresh": np.zeros(64, dtype=bool), "freshKnown": np.zeros(64, dtype=bool),
                "expected": np.zeros(64, dtype=bool), "expectedKnown": np.zeros(64, dtype=bool),
                "acquired": np.zeros(64, dtype=bool), "acquiredKnown": np.zeros(64, dtype=bool),
                "errorMask": np.zeros(64, dtype=bool), "error": np.full(64, -1, dtype=np.int16),
                "errorReasons": np.full(64, "", dtype=object), "pga": np.full(64, -1, dtype=np.int16),
                "pgaBypass": np.zeros(64, dtype=bool),
                "generation": _optional_int(row.get("generation")), "requestId": _optional_int(row.get("requestId")),
                "rowModes": ["NONE"] * 8, "rowUnits": [""] * 8, "rowScales": [None] * 8,
                "sessionId": str(row.get("sessionId") or ""),
                "bootId": _optional_int(row.get("bootId")),
                "connectionGeneration": _int_value(row.get("connectionGeneration"), 0),
                "deviceTimestampUs": _optional_int(row.get("deviceTimestampUs")),
                "hostTimestampUtc": str(row.get("hostTimestampUtc") or ""),
                "hostMonotonicNs": _optional_int(row.get("hostMonotonicNs")),
                "rowsGeneration": _optional_int(row.get("rowsGeneration")),
                "rowsRequestId": _optional_int(row.get("rowsRequestId")),
                "modeGeneration": _optional_int(row.get("modeGeneration")),
                "modeRequestId": _optional_int(row.get("modeRequestId")),
                "profileGeneration": _optional_int(row.get("profileGeneration")),
                "profileRequestId": _optional_int(row.get("profileRequestId")),
                "configuredRowProfile": _optional_profile(row.get("configuredRowProfile"), allow_none=False),
                "wireRowProfile": _optional_string(row.get("wireRowProfile")),
                "firmwareSession": str(row.get("firmwareSession") or ""),
                "configRevision": _optional_int(row.get("configRevision")),
                "boundarySeq": _optional_int(row.get("boundarySeq")),
                "rail": {
                    "avddUv": _optional_int(row.get("avdd")), "avssUv": _optional_int(row.get("avss")),
                    "railSpanUv": _optional_int(row.get("railSpan")), "railValid": _bool_value(row.get("railValid")),
                    "railFresh": _bool_value(row.get("railFresh")), "railAge": _optional_int(row.get("railAge")),
                    "railSource": str(row.get("railSource") or ""), "railReason": str(row.get("railReason") or ""),
                    "bootId": _optional_int(row.get("railBootId")),
                },
            },
        )
        row_index, col_index = _row_index(row.get("row")), _col_index(row.get("col"))
        cell_index = row_index * 8 + col_index
        group["rowModes"][row_index] = cell_mode
        group["rowUnits"][row_index] = str(row.get("unit") or unit)
        group["rowScales"][row_index] = (
            _optional_int(row.get("scale")) if row.get("scale") not in {None, ""} else (default_scale if cell_mode != "NONE" else None)
        )
        physical = _json_number(row.get("physicalValue"))
        if physical is None:
            physical = _json_number(row.get("correctedPf"))
        if physical is not None:
            group["values"][cell_index] = physical
        raw = _json_number(row.get("rawFixed"))
        if raw is not None:
            group["raw"][cell_index] = raw
        group["valid"][cell_index] = _bool_value(row.get("valid"))
        if row.get("fresh") not in {None, ""}:
            group["fresh"][cell_index] = _bool_value(row.get("fresh"))
            group["freshKnown"][cell_index] = _bool_value(row.get("freshKnown")) if row.get("freshKnown") not in {None, ""} else True
        if row.get("expected") not in {None, ""}:
            group["expected"][cell_index] = _bool_value(row.get("expected"))
            group["expectedKnown"][cell_index] = _bool_value(row.get("expectedKnown")) if row.get("expectedKnown") not in {None, ""} else True
        if row.get("acquired") not in {None, ""}:
            group["acquired"][cell_index] = _bool_value(row.get("acquired"))
            group["acquiredKnown"][cell_index] = _bool_value(row.get("acquiredKnown")) if row.get("acquiredKnown") not in {None, ""} else True
        group["errorMask"][cell_index] = _bool_value(row.get("error"))
        group["error"][cell_index] = _int_value(row.get("errorCode"), -1)
        group["errorReasons"][cell_index] = str(row.get("errorReason") or "")
        group["pga"][cell_index] = _int_value(row.get("pga"), -1)
        group["pgaBypass"][cell_index] = _bool_value(row.get("pgaBypass"))
    frames: list[SessionFrame] = []
    for _, group in sorted(groups.items()):
        active_modes = tuple(group["rowModes"][: group["rows"]])
        inferred_mode = active_modes[0] if active_modes and len(set(active_modes)) == 1 else "MIXED"
        mode = group["mode"] if group["mode"] == "MIXED" else inferred_mode
        if mode == "NONE":
            raise ValueError("session frame has no active physical row mode")
        unit, scale = _mode_unit_scale(mode)
        frames.append(
            SessionFrame(
                seq=group["seq"], timeSeconds=group["time"], rows=group["rows"],
                valuesPf=group["values"] if mode == "CAP" else np.full(64, np.nan), valid=group["valid"], source=group["source"],
                measurementMode=mode, unit=unit, scale=scale, physicalValues=group["values"], rawFixed=group["raw"],
                fresh=group["fresh"], freshKnown=group["freshKnown"], expected=group["expected"],
                expectedKnown=group["expectedKnown"], acquired=group["acquired"], acquiredKnown=group["acquiredKnown"],
                error=group["errorMask"], errorCodes=group["error"], errorReasons=group["errorReasons"],
                pga=group["pga"], pgaBypass=group["pgaBypass"], generation=group["generation"], requestId=group["requestId"],
                sessionId=group["sessionId"], bootId=group["bootId"], connectionGeneration=group["connectionGeneration"],
                deviceTimestampUs=group["deviceTimestampUs"], hostReceivedUtc=group["hostTimestampUtc"],
                hostReceivedMonotonicNs=group["hostMonotonicNs"], frameKind=mode,
                rowsGeneration=group["rowsGeneration"], rowsRequestId=group["rowsRequestId"],
                modeGeneration=group["modeGeneration"], modeRequestId=group["modeRequestId"],
                profileGeneration=group["profileGeneration"], profileRequestId=group["profileRequestId"],
                configuredRowProfile=group["configuredRowProfile"], wireRowProfile=group["wireRowProfile"],
                rowModes=tuple(group["rowModes"]), rowUnits=tuple(group["rowUnits"]),
                rowScales=tuple(group["rowScales"]), rail=group["rail"],
                firmwareSession=group["firmwareSession"], configRevision=group["configRevision"],
                boundarySeq=group["boundarySeq"],
            )
        )
    if not frames:
        raise ValueError("session file contains no frames")
    return frames


def _iter_frame_rows(frames: list[SessionFrame]) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    for frame_index, frame in enumerate(frames):
        values, raw = frame.physical_values(), frame.raw_fixed_values()
        valid, fresh = np.asarray(frame.valid, dtype=bool).reshape(64), frame.fresh_values()
        expected, acquired = frame.expected_values(), frame.acquired_values()
        expected_known, acquired_known = frame.expected_known_values(), frame.acquired_known_values()
        fresh_known = frame.fresh_known_values()
        error, errors = frame.error_values(), frame.error_code_values()
        error_reasons, pga, pga_bypass = frame.error_reason_values(), frame.pga_values(), frame.pga_bypass_values()
        row_modes, row_units, row_scales = frame.row_mode_values(), frame.row_unit_values(), frame.row_scale_values()
        rail = frame.rail or {}
        voltage_vss, voltage_normalised = _derived_voltage_values(frame)
        host_utc = frame.hostReceivedUtc
        if not host_utc and frame.hostWallTime is not None:
            host_utc = datetime.fromtimestamp(frame.hostWallTime, timezone.utc).isoformat()
        for row_index in range(8):
            for col_index in range(8):
                index = row_index * 8 + col_index
                physical = _blank_nan(values[index])
                raw_value = _blank_nan(raw[index])
                cell_mode = row_modes[row_index]
                unit = row_units[row_index]
                scale = row_scales[row_index]
                output.append(
                    {
                        "schemaVersion": SESSION_SCHEMA_VERSION,
                        "frameIndex": frame_index,
                        "sessionId": frame.sessionId,
                        "bootId": "" if frame.bootId is None else frame.bootId,
                        "connectionGeneration": frame.connectionGeneration,
                        "deviceTimestampUs": "" if frame.deviceTimestampUs is None else frame.deviceTimestampUs,
                        "hostTimestampUtc": host_utc,
                        "hostMonotonicNs": "" if frame.hostReceivedMonotonicNs is None else frame.hostReceivedMonotonicNs,
                        "seq": frame.seq,
                        "row": row_index + 1,
                        "col": col_index + 1,
                        "cell": _cell_label(row_index, col_index),
                        "mode": cell_mode,
                        "unit": unit,
                        "scale": "" if scale is None else scale,
                        "rawFixed": raw_value,
                        "physicalValue": physical,
                        "expected": bool(expected[index]),
                        "expectedKnown": bool(expected_known[index]),
                        "acquired": bool(acquired[index]),
                        "acquiredKnown": bool(acquired_known[index]),
                        "valid": bool(valid[index]),
                        "fresh": bool(fresh[index]),
                        "freshKnown": bool(fresh_known[index]),
                        "error": bool(error[index]),
                        "errorCode": "" if int(errors[index]) < 0 else int(errors[index]),
                        "errorReason": str(error_reasons[index]),
                        "pga": "" if int(pga[index]) < 0 else int(pga[index]),
                        "pgaBypass": bool(pga_bypass[index]),
                        "rowsGeneration": _blank_optional(frame.rowsGeneration),
                        "rowsRequestId": _blank_optional(frame.rowsRequestId),
                        "modeGeneration": _blank_optional(frame.modeGeneration),
                        "modeRequestId": _blank_optional(frame.modeRequestId),
                        "profileGeneration": _blank_optional(frame.profileGeneration),
                        "profileRequestId": _blank_optional(frame.profileRequestId),
                        "configuredRowProfile": _profile_text(frame.configuredRowProfile),
                        "wireRowProfile": frame.wireRowProfile or "",
                        "avdd": _rail_value(rail, "avddUv", "avdd"),
                        "avss": _rail_value(rail, "avssUv", "avss"),
                        "railSpan": _rail_value(rail, "railSpanUv", "railSpan"),
                        "railValid": bool(rail.get("railValid", False)),
                        "railFresh": bool(rail.get("railFresh", False)),
                        "railAge": _blank_optional(rail.get("railAge")),
                        "railSource": str(rail.get("railSource") or ""),
                        "railReason": str(rail.get("railReason") or ""),
                        "source": frame.source,
                        "firmwareSession": frame.firmwareSession,
                        "configRevision": _blank_optional(frame.configRevision),
                        "boundarySeq": _blank_optional(frame.boundarySeq),
                        "railBootId": _blank_optional(rail.get("bootId")),
                        "measurementMode": frame.mode,
                        "timeSeconds": frame.timeSeconds,
                        "rows": frame.rows,
                        "generation": _blank_optional(frame.generation),
                        "requestId": _blank_optional(frame.requestId),
                        "correctedPf": physical if cell_mode == "CAP" else "",
                        "valueUv": raw_value if cell_mode == "VOLT" else "",
                        "valueV": physical if cell_mode == "VOLT" else "",
                        "valueMilliOhm": raw_value if cell_mode == "RES" else "",
                        "valueOhm": physical if cell_mode == "RES" else "",
                        "voltageVssRelativeV": _blank_nan(voltage_vss[index]) if cell_mode == "VOLT" else "",
                        "voltageRailNormalised": _blank_nan(voltage_normalised[index]) if cell_mode == "VOLT" else "",
                    }
                )
    return output


def _frame_metadata_row(frame_index: int, frame: SessionFrame) -> dict[str, Any]:
    rail = frame.rail or {}
    return {
        "frameIndex": frame_index,
        "sessionId": frame.sessionId,
        "bootId": _blank_optional(frame.bootId),
        "connectionGeneration": frame.connectionGeneration,
        "deviceTimestampUs": _blank_optional(frame.deviceTimestampUs),
        "hostTimestampUtc": frame.hostReceivedUtc,
        "hostMonotonicNs": _blank_optional(frame.hostReceivedMonotonicNs),
        "seq": frame.seq,
        "rows": frame.rows,
        "frameKind": frame.mode,
        "rowsGeneration": _blank_optional(frame.rowsGeneration),
        "rowsRequestId": _blank_optional(frame.rowsRequestId),
        "modeGeneration": _blank_optional(frame.modeGeneration),
        "modeRequestId": _blank_optional(frame.modeRequestId),
        "profileGeneration": _blank_optional(frame.profileGeneration),
        "profileRequestId": _blank_optional(frame.profileRequestId),
        "configuredRowProfile": _profile_text(frame.configuredRowProfile),
        "wireRowProfile": frame.wireRowProfile or "",
        "railValid": bool(rail.get("railValid", False)),
        "railFresh": bool(rail.get("railFresh", False)),
        "railAge": _blank_optional(rail.get("railAge")),
        "avdd": _rail_value(rail, "avddUv", "avdd"),
        "avss": _rail_value(rail, "avssUv", "avss"),
        "railSpan": _rail_value(rail, "railSpanUv", "railSpan"),
        "railSource": str(rail.get("railSource") or ""),
        "railReason": str(rail.get("railReason") or ""),
        "source": frame.source,
        "firmwareSession": frame.firmwareSession,
        "configRevision": _blank_optional(frame.configRevision),
        "boundarySeq": _blank_optional(frame.boundarySeq),
        "railBootId": _blank_optional(rail.get("bootId")),
    }


def _wide_values(frame: SessionFrame, value_kind: str) -> np.ndarray:
    if value_kind == "ground":
        return frame.physical_values()
    relative, normalised = _derived_voltage_values(frame)
    if value_kind == "vss_relative":
        return relative
    if value_kind == "rail_normalized":
        return normalised
    raise ValueError(f"unsupported wide value kind: {value_kind}")


def _wide_csv(frames: list[SessionFrame], mode: str, *, value_kind: str = "ground") -> bytes:
    output = io.StringIO(newline="")
    cells = [_cell_label(row, col) for row in range(8) for col in range(8)]
    writer = csv.writer(output)
    writer.writerow(WIDE_IDENTITY_COLUMNS + cells)
    for frame_index, frame in enumerate(frames):
        values = _wide_values(frame, value_kind)
        valid = np.asarray(frame.valid, dtype=bool).reshape(64)
        fresh = frame.fresh_values()
        row_modes = frame.row_mode_values()
        row: list[Any] = [
            SESSION_SCHEMA_VERSION,
            frame_index,
            frame.sessionId,
            _blank_optional(frame.bootId),
            frame.connectionGeneration,
            _blank_optional(frame.deviceTimestampUs),
            frame.hostReceivedUtc,
            _blank_optional(frame.hostReceivedMonotonicNs),
            frame.seq,
            frame.rows,
            frame.mode,
            frame.firmwareSession,
            _blank_optional(frame.configRevision),
            _blank_optional(frame.boundarySeq),
        ]
        for index, value in enumerate(values):
            row_index = index // 8
            usable = (
                row_index < frame.rows
                and row_modes[row_index] == mode
                and bool(valid[index])
                and bool(fresh[index])
                and np.isfinite(value)
            )
            row.append(float(value) if usable else "")
        writer.writerow(row)
    return output.getvalue().encode("utf-8")


def _key_value_csv(values: dict[str, Any]) -> bytes:
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(["key", "value"])
    for key, value in values.items():
        writer.writerow([key, _string_value(value)])
    return output.getvalue().encode("utf-8")


def _frame_metadata_csv(frames: list[SessionFrame]) -> bytes:
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=FRAME_METADATA_COLUMNS)
    writer.writeheader()
    for frame_index, frame in enumerate(frames):
        writer.writerow(_frame_metadata_row(frame_index, frame))
    return output.getvalue().encode("utf-8")


def _mapping_csv(values: list[dict[str, Any]], fallback: tuple[str, ...]) -> bytes:
    keys = sorted({str(key) for value in values for key in value}) or list(fallback)
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=keys, extrasaction="ignore")
    writer.writeheader()
    for value in values:
        writer.writerow(
            {
                key: _json_text(value.get(key)) if isinstance(value.get(key), (dict, list, tuple)) else value.get(key)
                for key in keys
            }
        )
    return output.getvalue().encode("utf-8")


def _offsets_csv(offsets: np.ndarray) -> bytes:
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(["row", "col", "offsetPf"])
    for row in range(8):
        for col in range(8):
            writer.writerow([row + 1, col + 1, float(offsets[row, col])])
    return output.getvalue().encode("utf-8")
