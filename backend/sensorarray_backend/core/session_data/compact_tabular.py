"""One-row-per-frame scientific table; operation events are a separate stream.

Legacy V3 long data remains readable through tabular_io.  Physical values are
wide columns for analysis; raw fixed values and quality masks remain lossless.
"""
from __future__ import annotations

import csv
import io
import json
from typing import Any, Iterable, Iterator

import numpy as np

from .models import SessionFrame, _frame_from_history_dict

CELLS = [f"S{r}D{c}" for r in range(1, 9) for c in range(1, 9)]
SCALARS = ["sessionId", "firmwareSession", "connectionGeneration", "bootId", "configRevision", "boundarySeq", "seq", "rows", "measurementMode", "source", "unit", "scale", "deviceTimestampUs", "hostReceivedUtc", "hostWallTime", "hostReceivedMonotonicNs", "timeSeconds", "generation", "requestId", "rowsGeneration", "rowsRequestId", "modeGeneration", "modeRequestId", "profileGeneration", "profileRequestId", "wireRowProfile"]
MASKS = ["valid", "fresh", "expected", "acquired", "expectedKnown", "acquiredKnown", "freshKnown", "error", "pgaBypass"]
JSON_FIELDS = ["rowModes", "rowUnits", "rowScales", "configuredRowProfile", "errorCodes", "errorReasons", "pga", "rail"]
COLUMNS = ["compactVersion", *SCALARS, *CELLS, *(f"raw_{cell}" for cell in CELLS), *MASKS, *JSON_FIELDS]


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _number(value: float) -> float | None:
    return float(value) if np.isfinite(value) else None


def _mask(values: Any) -> str:
    return f"{sum(int(bit) << i for i, bit in enumerate(np.asarray(values, dtype=bool).reshape(64))):016X}"


def _unmask(text: Any) -> list[bool]:
    value = int(str(text), 16)
    return [bool(value & (1 << i)) for i in range(64)]


def _sparse(values: Any, default: Any) -> dict[str, Any]:
    return {str(i): value.item() if isinstance(value, np.generic) else value for i, value in enumerate(np.asarray(values).reshape(64)) if value != default}


def _unsparse(value: Any, default: Any) -> list[Any]:
    out = [default] * 64
    for index, item in json.loads(str(value or "{}")).items():
        i = int(index)
        if not 0 <= i < 64:
            raise ValueError("invalid compact cell index")
        out[i] = item
    return out


def compact_rows(frames: Iterable[SessionFrame]) -> Iterator[dict[str, Any]]:
    for frame in frames:
        row: dict[str, Any] = {"compactVersion": 1}
        for key in SCALARS:
            value = getattr(frame, key)
            # Exact decimal identities survive Excel's numeric precision limit.
            row[key] = str(value) if isinstance(value, int) and not isinstance(value, bool) else value
        row.update(zip(CELLS, map(_number, frame.physical_values()), strict=True))
        row.update(zip((f"raw_{cell}" for cell in CELLS), map(_number, frame.raw_fixed_values()), strict=True))
        masks = [frame.valid_matrix(), frame.fresh_values(), frame.expected_values(), frame.acquired_values(), frame.expected_known_values(), frame.acquired_known_values(), frame.fresh_known_values(), frame.error_values(), frame.pga_bypass_values()]
        row.update((key, _mask(value)) for key, value in zip(MASKS, masks, strict=True))
        row.update({
            "rowModes": _json(frame.row_mode_values()), "rowUnits": _json(frame.row_unit_values()), "rowScales": _json(frame.row_scale_values()),
            "configuredRowProfile": _json(frame.configuredRowProfile),
            "errorCodes": _json(_sparse(frame.error_code_values(), -1)),
            "errorReasons": _json(_sparse(frame.error_reason_values(), "")),
            "pga": _json(_sparse(frame.pga_values(), -1)), "rail": _json(frame.rail or {}),
        })
        yield row


def read_compact_rows(rows: Iterable[dict[str, Any]]) -> Iterator[SessionFrame]:
    for index, row in enumerate(rows):
        if str(row.get("compactVersion")) != "1":
            raise ValueError("unsupported compact frame table version")
        frame = {key: row.get(key) for key in SCALARS}
        frame["physicalValues"] = [None if row.get(cell) in {None, ""} else float(row[cell]) for cell in CELLS]
        frame["rawFixed"] = [None if row.get(f"raw_{cell}") in {None, ""} else float(row[f"raw_{cell}"]) for cell in CELLS]
        frame.update((key, _unmask(row[key])) for key in MASKS)
        for key in ("rowModes", "rowUnits", "rowScales", "configuredRowProfile", "rail"):
            frame[key] = json.loads(str(row.get(key) or "null"))
        frame["errorCodes"] = _unsparse(row.get("errorCodes"), -1)
        frame["errorReasons"] = _unsparse(row.get("errorReasons"), "")
        frame["pga"] = _unsparse(row.get("pga"), -1)
        yield _frame_from_history_dict(index, frame)


def write_compact_csv(handle: Any, frames: Iterable[SessionFrame]) -> None:
    writer = csv.DictWriter(handle, fieldnames=COLUMNS)
    writer.writeheader()
    writer.writerows(compact_rows(frames))


def compact_csv(frames: Iterable[SessionFrame]) -> bytes:
    output = io.StringIO(newline="")
    write_compact_csv(output, frames)
    return output.getvalue().encode("utf-8")
