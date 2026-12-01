from __future__ import annotations

import csv
import json
import io
import zipfile
from pathlib import Path

from .coercion import (
    _string_value,
)
from .models import SessionFrame, SessionModel
from .compact_tabular import COLUMNS, compact_csv, compact_rows, read_compact_rows, write_compact_csv
from .tabular_schema import (
    _rows_to_frames,
)


def _export_csv(model: SessionModel) -> bytes:
    return compact_csv(model.frames)


def _export_xlsx(model: SessionModel) -> bytes:
    try:
        from openpyxl import Workbook
    except ImportError as exc:
        raise RuntimeError("openpyxl is required for XLSX export") from exc
    workbook = Workbook(write_only=True)
    metadata = workbook.create_sheet("metadata")
    metadata.append(["key", "value"])
    for key, value in model.metadata.items():
        metadata.append([key, _string_value(value)])
    frames = workbook.create_sheet("frames")
    frames.append(COLUMNS)
    for index, row in enumerate(compact_rows(model.frames)):
        if index and index % 1_048_575 == 0:
            frames = workbook.create_sheet(f"frames_{index // 1_048_575 + 1}")
            frames.append(COLUMNS)
        frames.append([row[column] for column in COLUMNS])
    events = workbook.create_sheet("events")
    events.append(["kind", "hostTimestampUtc", "afterFrameSeq", "eventJson"])
    for event in model.events:
        events.append([str(event.get("kind") or ""), str(event.get("hostTimestampUtc") or ""), str(event.get("afterFrameSeq") or ""), json.dumps(event, ensure_ascii=False, allow_nan=False)])
    offsets = workbook.create_sheet("cap_offsets")
    offsets.append(["row", "col", "offsetPf"])
    for ri in range(8):
        for ci in range(8):
            offsets.append([ri + 1, ci + 1, float(model.offsetsPf[ri, ci])])
    output = io.BytesIO()
    workbook.save(output)
    return output.getvalue()


def _export_zip(model: SessionModel) -> bytes:
    """Compact data and separate operation/lifecycle events; no diagnostic log duplication."""
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=3) as archive:
        archive.writestr("metadata.json", json.dumps({**model.metadata, "compactVersion": 1, "display": model.display, "offsetsPf": model.offsetsPf.tolist()}, ensure_ascii=False, allow_nan=False))
        with archive.open("frames.csv", "w") as raw:
            with io.TextIOWrapper(raw, encoding="utf-8", newline="") as handle:
                write_compact_csv(handle, model.frames)
        archive.writestr("events.jsonl", "".join(json.dumps(event, ensure_ascii=False, allow_nan=False) + "\n" for event in model.events))
    return output.getvalue()


def _load_csv(path: Path) -> list[SessionFrame]:
    with path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        fields = set(reader.fieldnames or [])
        if "compactVersion" in fields:
            return list(read_compact_rows(reader))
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
        names = [name for name in workbook.sheetnames if name == "frames" or (name.startswith("frames_") and name[7:].isdigit())]
        names.sort(key=lambda name: 1 if name == "frames" else int(name[7:]))
        def table_rows():
            for name in names:
                iterator = workbook[name].iter_rows(values_only=True)
                header = [str(value or "") for value in next(iterator, ())]
                for row in iterator:
                    yield dict(zip(header, row, strict=False))
        first_header = [str(v or "") for v in next(workbook["frames"].iter_rows(values_only=True), ())]
        if not first_header:
            raise ValueError("XLSX frames sheet is empty")
        if "compactVersion" in first_header:
            return list(read_compact_rows(table_rows()))
        return _rows_to_frames(table_rows())
    finally:
        workbook.close()


def _load_zip(path: Path) -> list[SessionFrame]:
    try:
        with zipfile.ZipFile(path, "r") as archive:
            if "frames.csv" in archive.namelist():
                with archive.open("frames.csv") as raw:
                    return list(read_compact_rows(csv.DictReader(io.TextIOWrapper(raw, encoding="utf-8", newline=""))))
            if "quality_long.csv" not in archive.namelist():
                raise ValueError("ZIP session bundle is missing quality_long.csv")
            with archive.open("quality_long.csv", "r") as raw:
                text = io.TextIOWrapper(raw, encoding="utf-8", newline="")
                reader = csv.DictReader(text)
                return _rows_to_frames(reader)
    except zipfile.BadZipFile as exc:
        raise ValueError("invalid ZIP session bundle") from exc
