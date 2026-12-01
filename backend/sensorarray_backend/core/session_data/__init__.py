from __future__ import annotations

from pathlib import Path
from .recording_archive import is_recording_archive, iter_recording_archive
from typing import Any

from .coercion import (
    CSV_COLUMNS,
    SESSION_DATA_FORMATS,
    SESSION_SCHEMA_VERSION,
    SIGNED_INT_MISSING,
)
from .models import SessionFrame, SessionModel, session_model_from_payload
from .tabular_io import (
    _export_csv,
    _export_xlsx,
    _export_zip,
    _load_csv,
    _load_xlsx,
    _load_zip,
)
from .tensor_io import (
    _export_h5,
    _export_mat,
    _load_h5,
    _load_mat,
)
from .wire_ascii import frames_to_cap_ascii_bytes, frames_to_measurement_ascii_bytes

__all__ = [
    "CSV_COLUMNS",
    "SESSION_DATA_FORMATS",
    "SESSION_SCHEMA_VERSION",
    "SIGNED_INT_MISSING",
    "SessionFrame",
    "SessionModel",
    "export_session_bytes",
    "frames_to_cap_ascii_bytes",
    "frames_to_measurement_ascii_bytes",
    "load_session_frames",
    "normalise_session_format",
    "session_model_from_payload",
]


def normalise_session_format(value: str | None) -> str:
    fmt = str(value or "h5").strip().lower().lstrip(".")
    if fmt not in SESSION_DATA_FORMATS:
        raise ValueError("session export format must be csv, xlsx, mat, h5, or zip")
    return fmt


def export_session_bytes(payload: dict[str, Any], fmt: str) -> tuple[bytes, str, str]:
    selected = normalise_session_format(fmt)
    model = session_model_from_payload(payload)
    if selected == "csv":
        return _export_csv(model), "text/csv; charset=utf-8", "csv"
    if selected == "xlsx":
        return _export_xlsx(model), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "xlsx"
    if selected == "mat":
        return _export_mat(model), "application/octet-stream", "mat"
    if selected == "zip":
        return _export_zip(model), "application/zip", "zip"
    return _export_h5(model), "application/x-hdf5", "h5"


def load_session_frames(path: str | Path) -> list[SessionFrame]:
    source = Path(path)
    suffix = source.suffix.lower().lstrip(".")
    if suffix == "csv":
        return _load_csv(source)
    if suffix == "xlsx":
        return _load_xlsx(source)
    if suffix == "mat":
        return _load_mat(source)
    if suffix in {"h5", "hdf5"}:
        return _load_h5(source)
    if suffix == "zip":
        if is_recording_archive(source):
            return list(iter_recording_archive(source))
        return _load_zip(source)
    raise ValueError("session import format must be csv, xlsx, mat, h5, or zip")
