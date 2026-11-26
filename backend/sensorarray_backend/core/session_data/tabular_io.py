from __future__ import annotations

import csv
import io
import zipfile
from pathlib import Path
from typing import Any

import numpy as np

from .coercion import (
    CSV_COLUMNS,
    SESSION_SCHEMA_VERSION,
    _blank_optional,
    _cell_label,
    _json_number,
    _json_text,
    _string_value,
)
from .models import SessionFrame, SessionModel
from .tabular_schema import (
    FRAME_METADATA_COLUMNS,
    WIDE_IDENTITY_COLUMNS,
    _frame_metadata_csv,
    _frame_metadata_row,
    _iter_frame_rows,
    _key_value_csv,
    _mapping_csv,
    _offsets_csv,
    _rows_to_frames,
    _wide_csv,
    _wide_values,
)


def _export_csv(model: SessionModel) -> bytes:
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=CSV_COLUMNS)
    writer.writeheader()
    writer.writerows(_iter_frame_rows(model.frames))
    return output.getvalue().encode("utf-8")


def _export_xlsx(model: SessionModel) -> bytes:
    try:
        from openpyxl import Workbook
    except ImportError as exc:
        raise RuntimeError("openpyxl is required for XLSX export") from exc
    workbook = Workbook()
    metadata_sheet = workbook.active
    metadata_sheet.title = "metadata"
    metadata_sheet.append(["key", "value"])
    for key, value in model.metadata.items():
        metadata_sheet.append([key, _string_value(value)])
    frame_metadata = workbook.create_sheet("frame_metadata")
    frame_metadata.append(FRAME_METADATA_COLUMNS)
    for frame_index, frame in enumerate(model.frames):
        row = _frame_metadata_row(frame_index, frame)
        frame_metadata.append([row[column] for column in FRAME_METADATA_COLUMNS])
    for mode, sheet_name in (("CAP", "cap_wide"), ("VOLT", "volt_wide"), ("RES", "res_wide")):
        _append_wide_sheet(workbook.create_sheet(sheet_name), model.frames, mode)
    _append_wide_sheet(workbook.create_sheet("volt_vss_wide"), model.frames, "VOLT", value_kind="vss_relative")
    _append_wide_sheet(workbook.create_sheet("volt_normalized_wide"), model.frames, "VOLT", value_kind="rail_normalized")
    canonical_rows = _iter_frame_rows(model.frames)
    quality_sheet = workbook.create_sheet("quality_long")
    quality_sheet.append(CSV_COLUMNS)
    for row in canonical_rows:
        quality_sheet.append([row[column] for column in CSV_COLUMNS])
    # Compatibility sheet retained for V2 importers; it now contains the same
    # lossless V3 mother table as quality_long.
    frames_sheet = workbook.create_sheet("frames")
    frames_sheet.append(CSV_COLUMNS)
    for row in canonical_rows:
        frames_sheet.append([row[column] for column in CSV_COLUMNS])
    offsets_sheet = workbook.create_sheet("cap_offsets")
    offsets_sheet.append(["row", "col", "offsetPf"])
    for row_index in range(8):
        for col_index in range(8):
            offsets_sheet.append([row_index + 1, col_index + 1, float(model.offsetsPf[row_index, col_index])])
    events_sheet = workbook.create_sheet("events")
    _append_mapping_sheet(events_sheet, model.events)
    logs_sheet = workbook.create_sheet("logs")
    logs_sheet.append(["timestamp", "source", "channel", "tag", "category", "severity", "rawText"])
    for row in model.rawLogs:
        logs_sheet.append([row.get("timestamp"), row.get("source"), row.get("channel"), row.get("tag"), row.get("category"), row.get("severity"), row.get("rawText")])
    output = io.BytesIO()
    workbook.save(output)
    return output.getvalue()


def _append_wide_sheet(
    sheet: Any,
    frames: list[SessionFrame],
    mode: str,
    *,
    value_kind: str = "ground",
) -> None:
    cells = [_cell_label(row, col) for row in range(8) for col in range(8)]
    sheet.append(WIDE_IDENTITY_COLUMNS + cells)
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
            row.append(_json_number(value) if usable else None)
        sheet.append(row)


def _append_mapping_sheet(sheet: Any, values: list[dict[str, Any]]) -> None:
    keys = sorted({str(key) for value in values for key in value})
    if not keys:
        sheet.append(["kind", "hostTimestampUtc"])
        return
    sheet.append(keys)
    for value in values:
        sheet.append(
            [
                _json_text(value.get(key)) if isinstance(value.get(key), (dict, list, tuple)) else value.get(key)
                for key in keys
            ]
        )


def _export_zip(model: SessionModel) -> bytes:
    """Return the lossless multi-table CSV bundle required for Mixed data."""

    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("metadata.csv", _key_value_csv(model.metadata))
        archive.writestr("frame_metadata.csv", _frame_metadata_csv(model.frames))
        archive.writestr("cap_wide.csv", _wide_csv(model.frames, "CAP"))
        archive.writestr("volt_wide.csv", _wide_csv(model.frames, "VOLT"))
        archive.writestr("res_wide.csv", _wide_csv(model.frames, "RES"))
        archive.writestr("volt_vss_wide.csv", _wide_csv(model.frames, "VOLT", value_kind="vss_relative"))
        archive.writestr("volt_normalized_wide.csv", _wide_csv(model.frames, "VOLT", value_kind="rail_normalized"))
        archive.writestr("quality_long.csv", _export_csv(model))
        archive.writestr("events.csv", _mapping_csv(model.events, ("kind", "hostTimestampUtc")))
        archive.writestr(
            "logs.csv",
            _mapping_csv(
                model.rawLogs,
                ("timestamp", "source", "channel", "tag", "category", "severity", "rawText"),
            ),
        )
        archive.writestr("cap_offsets.csv", _offsets_csv(model.offsetsPf))
    return output.getvalue()


def _load_csv(path: Path) -> list[SessionFrame]:
    with path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        fields = set(reader.fieldnames or [])
        required = {"frameIndex", "seq", "rows", "row", "col", "valid"}
        missing = sorted(required - fields)
        if missing or not ({"physicalValue", "correctedPf"} & fields):
            detail = missing or ["physicalValue or correctedPf"]
            raise ValueError(f"CSV missing required columns: {', '.join(detail)}")
        return _rows_to_frames(reader)


def _load_xlsx(path: Path) -> list[SessionFrame]:
    try:
        from openpyxl import load_workbook
    except ImportError as exc:
        raise RuntimeError("openpyxl is required for XLSX import") from exc
    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        if "frames" not in workbook.sheetnames:
            raise ValueError("XLSX missing required sheet: frames")
        rows = list(workbook["frames"].iter_rows(values_only=True))
        if not rows:
            raise ValueError("XLSX frames sheet is empty")
        header = [str(value or "") for value in rows[0]]
        return _rows_to_frames(dict(zip(header, row, strict=False)) for row in rows[1:])
    finally:
        workbook.close()


def _load_zip(path: Path) -> list[SessionFrame]:
    try:
        with zipfile.ZipFile(path, "r") as archive:
            if "quality_long.csv" not in archive.namelist():
                raise ValueError("ZIP session bundle is missing quality_long.csv")
            with archive.open("quality_long.csv", "r") as raw:
                text = io.TextIOWrapper(raw, encoding="utf-8", newline="")
                reader = csv.DictReader(text)
                return _rows_to_frames(reader)
    except zipfile.BadZipFile as exc:
        raise ValueError("invalid ZIP session bundle") from exc
