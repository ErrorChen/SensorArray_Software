from __future__ import annotations

import math
from typing import Any

import numpy as np

SESSION_DATA_FORMATS = {"csv", "xlsx", "mat", "h5", "zip"}
SESSION_SCHEMA_VERSION = 3
SIGNED_INT_MISSING = np.iinfo(np.int64).min

CSV_COLUMNS = [
    "schemaVersion",
    "frameIndex",
    "sessionId",
    "bootId",
    "connectionGeneration",
    "deviceTimestampUs",
    "hostTimestampUtc",
    "hostMonotonicNs",
    "seq",
    "row",
    "col",
    "cell",
    "mode",
    "unit",
    "scale",
    "rawFixed",
    "physicalValue",
    "expected",
    "expectedKnown",
    "acquired",
    "acquiredKnown",
    "valid",
    "fresh",
    "freshKnown",
    "error",
    "errorCode",
    "errorReason",
    "pga",
    "pgaBypass",
    "rowsGeneration",
    "rowsRequestId",
    "modeGeneration",
    "modeRequestId",
    "profileGeneration",
    "profileRequestId",
    "configuredRowProfile",
    "wireRowProfile",
    "avdd",
    "avss",
    "railSpan",
    "railValid",
    "railFresh",
    "railAge",
    "railSource",
    "railReason",
    "source",
    "firmwareSession",
    "configRevision",
    "boundarySeq",
    "railBootId",
    # Compatibility aliases retained for existing V2 analysis scripts.
    "measurementMode",
    "timeSeconds",
    "rows",
    "generation",
    "requestId",
    # Quantity-specific aliases keep files self-describing and preserve the
    # established CAP column for existing analysis scripts.
    "correctedPf",
    "valueUv",
    "valueV",
    "valueMilliOhm",
    "valueOhm",
    "voltageVssRelativeV",
    "voltageRailNormalised",
]


def _mode_value(value: Any) -> str:
    mode = str(value or "CAP").strip().upper()
    mode = {"CAPACITANCE": "CAP", "VOLTAGE": "VOLT", "RESISTANCE": "RES"}.get(mode, mode)
    if mode not in {"CAP", "VOLT", "RES", "MIXED"}:
        raise ValueError(f"unsupported measurement mode: {value}")
    return mode


def _mode_unit_scale(mode: str) -> tuple[str, int]:
    return {"CAP": ("pF", -6), "VOLT": ("V", -6), "RES": ("ohm", -3), "MIXED": ("", 0)}[
        _mode_value(mode)
    ]


def _known_values(value: np.ndarray | None, default: bool) -> np.ndarray:
    if value is None:
        return np.full(64, bool(default), dtype=bool)
    return np.asarray(value, dtype=bool).reshape(64)


def _profile_tuple(value: Any, *, allow_none: bool) -> tuple[str, ...]:
    if isinstance(value, str):
        aliases = {"C": "CAP", "V": "VOLT", "R": "RES", "N": "NONE"}
        values = tuple(aliases.get(char, char) for char in value.strip().upper())
    else:
        try:
            values = tuple(str(item).strip().upper() for item in value)
        except TypeError as exc:
            raise ValueError("row profile must contain exactly 8 values") from exc
    if len(values) != 8:
        raise ValueError("row profile must contain exactly 8 values")
    allowed = {"CAP", "VOLT", "RES", "NONE"} if allow_none else {"CAP", "VOLT", "RES"}
    if any(item not in allowed for item in values):
        raise ValueError("row profile contains an unsupported mode")
    return values


def _optional_profile(value: Any, *, allow_none: bool = True) -> tuple[str, ...] | None:
    if value is None or (isinstance(value, str) and value == ""):
        return None
    return _profile_tuple(value, allow_none=allow_none)


def _string_tuple(value: Any, default: str) -> tuple[str, ...]:
    try:
        values = tuple(str(item) if item is not None else default for item in value)
    except TypeError as exc:
        raise ValueError("row metadata must contain exactly 8 values") from exc
    if len(values) != 8:
        raise ValueError("row metadata must contain exactly 8 values")
    return values


def _optional_string_tuple(value: Any) -> tuple[str, ...] | None:
    if value is None:
        return None
    return _string_tuple(value, "")


def _optional_scale_tuple(value: Any) -> tuple[int | None, ...] | None:
    if value is None:
        return None
    try:
        values = tuple(None if item is None or item == "" else int(item) for item in value)
    except (TypeError, ValueError) as exc:
        raise ValueError("row scale metadata must contain integers or null") from exc
    if len(values) != 8:
        raise ValueError("row scale metadata must contain exactly 8 values")
    return values


def _configured_profile_wire(profile: tuple[str, ...]) -> str:
    return "".join({"CAP": "C", "VOLT": "V", "RES": "R"}[mode] for mode in _profile_tuple(profile, allow_none=False))


def _profile_text(profile: tuple[str, ...] | None) -> str:
    if profile is None:
        return ""
    return _configured_profile_wire(profile)


def _flat_numeric_list(value: Any) -> np.ndarray:
    out = np.full(64, np.nan)
    if isinstance(value, (list, tuple, np.ndarray)):
        for index, item in enumerate(np.asarray(value, dtype=object).reshape(-1)[:64]):
            number = _json_number(item)
            if number is not None:
                out[index] = number
    return out


def _flat_bool_list(value: Any, default: np.ndarray) -> np.ndarray:
    if not isinstance(value, (list, tuple, np.ndarray)):
        return np.asarray(default, dtype=bool).reshape(64).copy()
    out = np.zeros(64, dtype=bool)
    flat = np.asarray(value, dtype=object).reshape(-1)
    for index, item in enumerate(flat[:64]):
        out[index] = bool(item)
    return out


def _flat_int_list(value: Any, fill: int) -> np.ndarray:
    out = np.full(64, fill, dtype=np.int16)
    if isinstance(value, (list, tuple, np.ndarray)):
        for index, item in enumerate(np.asarray(value, dtype=object).reshape(-1)[:64]):
            if item not in {None, ""}:
                out[index] = _int_value(item, fill)
    return out


def _flat_string_list(value: Any, fill: str) -> np.ndarray:
    out = np.full(64, fill, dtype=object)
    if isinstance(value, (list, tuple, np.ndarray)):
        for index, item in enumerate(np.asarray(value, dtype=object).reshape(-1)[:64]):
            if item is not None:
                out[index] = str(item)
    return out


def _matrix_from_json(value: Any, default: float = np.nan) -> np.ndarray:
    matrix = np.full((8, 8), default, dtype=np.float64)
    if not isinstance(value, list):
        return matrix
    for row_index, row in enumerate(value[:8]):
        if isinstance(row, list):
            for col_index, item in enumerate(row[:8]):
                number = _json_number(item)
                if number is not None:
                    matrix[row_index, col_index] = number
    return matrix


def _bool_matrix_from_json(value: Any) -> np.ndarray:
    matrix = np.zeros((8, 8), dtype=bool)
    if isinstance(value, list):
        for row_index, row in enumerate(value[:8]):
            if isinstance(row, list):
                for col_index, item in enumerate(row[:8]):
                    matrix[row_index, col_index] = bool(item)
    return matrix


def _flat_numeric_matrix(value: Any) -> np.ndarray:
    return _matrix_from_json(value).reshape(64)


def _flat_bool_matrix(value: Any, default: np.ndarray) -> np.ndarray:
    return _bool_matrix_from_json(value).reshape(64) if isinstance(value, list) else np.asarray(default, dtype=bool).reshape(64)


def _flat_int_matrix(value: Any, fill: int) -> np.ndarray:
    if not isinstance(value, list):
        return np.full(64, fill, dtype=np.int16)
    out = np.full((8, 8), fill, dtype=np.int16)
    for row_index, row in enumerate(value[:8]):
        if isinstance(row, list):
            for col_index, item in enumerate(row[:8]):
                if item is not None:
                    out[row_index, col_index] = _int_value(item, fill)
    return out.reshape(64)


def _flat_string_matrix(value: Any, fill: str) -> np.ndarray:
    if not isinstance(value, list):
        return np.full(64, fill, dtype=object)
    out = np.full((8, 8), fill, dtype=object)
    for row_index, row in enumerate(value[:8]):
        if isinstance(row, list):
            for col_index, item in enumerate(row[:8]):
                if item is not None:
                    out[row_index, col_index] = str(item)
    return out.reshape(64)


def _json_number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if np.isfinite(number) else None


def _blank_nan(value: Any) -> float | str:
    number = _json_number(value)
    return "" if number is None else number


def _bool_value(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "y"}


def _optional_int(value: Any) -> int | None:
    if value in {None, ""}:
        return None
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, np.integer)):
        return int(value)
    try:
        text = str(value).strip()
        if not text:
            return None
        try:
            return int(text, 10)
        except ValueError:
            return int(text, 0)
    except (TypeError, ValueError):
        try:
            parsed = float(value)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(parsed) or not parsed.is_integer():
            return None
        return int(parsed)


def _optional_float(value: Any) -> float | None:
    if value in {None, ""}:
        return None
    return _json_number(value)


def _optional_string(value: Any) -> str | None:
    if value in {None, ""}:
        return None
    return str(value)


def _int_value(value: Any, default: int) -> int:
    parsed = _optional_int(value)
    return default if parsed is None else parsed


def _float_value(value: Any, default: float) -> float:
    number = _json_number(value)
    return default if number is None else number


def _rows_value(value: Any, default: int) -> int:
    rows = _int_value(value, default)
    if not 1 <= rows <= 8:
        raise ValueError("rows must be 1..8")
    return rows


def _row_index(value: Any) -> int:
    index = _int_value(value, 0) - 1
    if not 0 <= index < 8:
        raise ValueError("row must be 1..8")
    return index


def _col_index(value: Any) -> int:
    index = _int_value(value, 0) - 1
    if not 0 <= index < 8:
        raise ValueError("col must be 1..8")
    return index


def _cell_label(row_index: int, col_index: int) -> str:
    return f"S{row_index + 1}D{col_index + 1}"


def _string_value(value: Any) -> str:
    return "" if value is None else str(value)


def _blank_optional(value: Any) -> Any:
    return "" if value is None else value


def _rail_value(rail: dict[str, Any], primary: str, alias: str) -> Any:
    value = rail.get(primary)
    if value is None:
        value = rail.get(alias)
    return "" if value is None else value


def _json_text(value: Any) -> str:
    from sensorarray_backend.core.json_sanitize import strict_json_dumps

    return strict_json_dumps(value)
