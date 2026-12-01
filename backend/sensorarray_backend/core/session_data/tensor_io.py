from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import numpy as np

from .coercion import (
    SESSION_SCHEMA_VERSION,
    SIGNED_INT_MISSING,
    _float_value,
    _int_value,
    _json_text,
    _mode_unit_scale,
    _mode_value,
    _optional_profile,
    _profile_text,
    _rail_value,
    _rows_value,
    _string_value,
)
from .models import SessionFrame, SessionModel
from .tabular_schema import _derived_voltage_values


def _export_mat(model: SessionModel) -> bytes:
    try:
        from scipy.io import savemat
    except ImportError as exc:
        raise RuntimeError("scipy is required for MAT export") from exc
    arrays = _frame_arrays(model.frames)
    payload: dict[str, Any] = {
        "session_schema_version": np.asarray([SESSION_SCHEMA_VERSION], dtype=np.int16),
        "current_matrix": model.currentMatrix,
        "current_valid_mask": model.currentValidMask.astype(np.uint8),
        "offsets_pf": model.offsetsPf,
        "events_json": np.asarray([_json_text(event) for event in model.events], dtype=object),
        "cap_values": arrays["frames_cap_values"],
        "volt_values_ground": arrays["frames_volt_values_ground"],
        "volt_values_vss_relative": arrays["frames_volt_values_vss_relative"],
        "volt_values_rail_normalized": arrays["frames_volt_values_rail_normalized"],
        "res_values": arrays["frames_res_values"],
        "row_modes": arrays["frames_row_modes"],
        "wire_profiles": arrays["frame_wire_profiles"],
        "expected_mask": arrays["frames_expected_mask"],
        "acquired_mask": arrays["frames_acquired_mask"],
        "fresh_mask": arrays["frames_fresh_mask"],
        "valid_mask": arrays["frames_valid_mask"],
        "error_codes": arrays["frames_error_codes"],
        "pga": arrays["frames_pga"],
        **arrays,
    }
    if all(frame.mode == "CAP" for frame in model.frames):
        payload["current_matrix_pf"] = model.currentMatrix
        payload["frames_values_pf"] = arrays["frames_physical_values"]
    output = io.BytesIO()
    savemat(output, payload, do_compression=True)
    return output.getvalue()


def _export_h5(model: SessionModel) -> bytes:
    try:
        import h5py
    except ImportError as exc:
        raise RuntimeError("h5py is required for HDF5 export") from exc
    arrays = _frame_arrays(model.frames)
    output = io.BytesIO()
    with h5py.File(output, "w") as handle:
        metadata = handle.create_group("metadata")
        metadata.attrs["schema_version"] = SESSION_SCHEMA_VERSION
        for key, value in model.metadata.items():
            metadata.attrs[str(key)] = _string_value(value)
        current = handle.create_group("current")
        current.create_dataset("matrix", data=model.currentMatrix)
        current.create_dataset("valid_mask", data=model.currentValidMask.astype(np.uint8))
        string_dtype = h5py.string_dtype(encoding="utf-8")
        frames = handle.create_group("frames")
        for name, value in arrays.items():
            if value.dtype.kind in {"U", "O"}:
                dataset_name = name.removeprefix("frame_")
                dataset_name = dataset_name.removeprefix("frames_")
                # Variable-length HDF5 strings live in an uncompressed heap.
                # Store exact UTF-8 bytes at the actual maximum byte width;
                # repeated identities/reasons then compress with their chunk.
                encoded = [("" if item is None else str(item)).encode("utf-8") for item in value.ravel()]
                width = max(1, max((len(item) for item in encoded), default=0))
                str_array = np.asarray(encoded, dtype=f"S{width}").reshape(value.shape)
                frames.create_dataset(dataset_name, data=str_array, compression="gzip", compression_opts=3, shuffle=True)
            elif name.startswith("frame_"):
                frames.create_dataset(name.removeprefix("frame_"), data=value, compression="gzip", compression_opts=3, shuffle=True)
            elif name.startswith("frames_"):
                frames.create_dataset(name.removeprefix("frames_"), data=value, compression="gzip", compression_opts=3, shuffle=True)
        offsets = handle.create_group("capacitance")
        offsets.create_dataset("offsets_pf", data=model.offsetsPf)
        if all(frame.mode == "CAP" for frame in model.frames):
            current["matrix_pf"] = current["matrix"]
            frames["values_pf"] = frames["physical_values"]
        handle.create_dataset("events", data=np.asarray([_json_text(event) for event in model.events], dtype=object), dtype=string_dtype)
    return output.getvalue()


def _load_mat(path: Path) -> list[SessionFrame]:
    try:
        from scipy.io import loadmat
    except ImportError as exc:
        raise RuntimeError("scipy is required for MAT import") from exc
    payload = loadmat(path)
    if "frames_physical_values" in payload:
        return _arrays_to_frames(
            payload["frames_physical_values"], payload["frames_valid_mask"], payload.get("frames_fresh_mask"),
            payload.get("frames_raw_fixed"), payload.get("frames_error_codes"), payload.get("frames_pga"),
            payload["frame_seq"].ravel(), payload["frame_time_seconds"].ravel(), payload["frame_rows"].ravel(),
            payload.get("frame_mode"), payload.get("frame_unit"), payload.get("frame_scale"), payload.get("frame_source"),
            payload.get("frame_generation"), payload.get("frame_request_id"),
            payload,
        )
    required = ["frames_values_pf", "frames_valid_mask", "frame_seq", "frame_time_seconds", "frame_rows"]
    missing = [name for name in required if name not in payload]
    if missing:
        raise ValueError(f"MAT missing required variables: {', '.join(missing)}")
    return _arrays_to_frames(
        payload["frames_values_pf"], payload["frames_valid_mask"], None, None, None, None,
        payload["frame_seq"].ravel(), payload["frame_time_seconds"].ravel(), payload["frame_rows"].ravel(),
        None, None, None, None, None, None,
    )


def _load_h5(path: Path) -> list[SessionFrame]:
    try:
        import h5py
    except ImportError as exc:
        raise RuntimeError("h5py is required for HDF5 import") from exc
    with h5py.File(path, "r") as handle:
        if "frames/physical_values" in handle:
            return _arrays_to_frames(
                handle["frames/physical_values"][()], handle["frames/valid_mask"][()],
                _h5_optional(handle, "frames/fresh_mask"), _h5_optional(handle, "frames/raw_fixed"),
                _h5_optional(handle, "frames/error_codes"), _h5_optional(handle, "frames/pga"),
                handle["frames/seq"][()], handle["frames/time_seconds"][()], handle["frames/rows"][()],
                _h5_optional(handle, "frames/mode"), _h5_optional(handle, "frames/unit"),
                _h5_optional(handle, "frames/scale"), _h5_optional(handle, "frames/source"),
                _h5_optional(handle, "frames/generation"), _h5_optional(handle, "frames/request_id"),
                _h5_group_dict(handle, "frames"),
            )
        required = ["frames/values_pf", "frames/valid_mask", "frames/seq", "frames/time_seconds", "frames/rows"]
        missing = [name for name in required if name not in handle]
        if missing:
            raise ValueError(f"HDF5 missing required datasets: {', '.join(missing)}")
        return _arrays_to_frames(
            handle["frames/values_pf"][()], handle["frames/valid_mask"][()], None, None, None, None,
            handle["frames/seq"][()], handle["frames/time_seconds"][()], handle["frames/rows"][()],
            None, None, None, None, None, None,
        )


def _frame_arrays(frames: list[SessionFrame]) -> dict[str, np.ndarray]:
    physical = np.stack([frame.values_matrix() for frame in frames], axis=0)
    row_modes = np.asarray([frame.row_mode_values() for frame in frames], dtype="U8")
    cap_values = np.where(row_modes[:, :, None] == "CAP", physical, np.nan)
    volt_values = np.where(row_modes[:, :, None] == "VOLT", physical, np.nan)
    res_values = np.where(row_modes[:, :, None] == "RES", physical, np.nan)
    derived = [_derived_voltage_values(frame) for frame in frames]
    volt_vss_relative = np.stack([item[0].reshape(8, 8) for item in derived], axis=0)
    volt_rail_normalized = np.stack([item[1].reshape(8, 8) for item in derived], axis=0)
    rail_valid = np.asarray([bool((frame.rail or {}).get("railValid", False)) for frame in frames], dtype=np.uint8)
    rail_fresh = np.asarray([bool((frame.rail or {}).get("railFresh", False)) for frame in frames], dtype=np.uint8)
    return {
        "frames_physical_values": physical,
        "frames_cap_values": cap_values,
        "frames_volt_values_ground": volt_values,
        "frames_volt_values_vss_relative": volt_vss_relative,
        "frames_volt_values_rail_normalized": volt_rail_normalized,
        "frames_res_values": res_values,
        "frames_raw_fixed": np.stack([frame.raw_fixed_values().reshape(8, 8) for frame in frames], axis=0),
        "frames_valid_mask": np.stack([frame.valid_matrix().astype(np.uint8) for frame in frames], axis=0),
        "frames_fresh_mask": np.stack([frame.fresh_values().reshape(8, 8).astype(np.uint8) for frame in frames], axis=0),
        "frames_expected_mask": np.stack([frame.expected_values().reshape(8, 8).astype(np.uint8) for frame in frames], axis=0),
        "frames_acquired_mask": np.stack([frame.acquired_values().reshape(8, 8).astype(np.uint8) for frame in frames], axis=0),
        "frames_expected_known_mask": np.stack([frame.expected_known_values().reshape(8, 8).astype(np.uint8) for frame in frames], axis=0),
        "frames_acquired_known_mask": np.stack([frame.acquired_known_values().reshape(8, 8).astype(np.uint8) for frame in frames], axis=0),
        "frames_fresh_known_mask": np.stack([frame.fresh_known_values().reshape(8, 8).astype(np.uint8) for frame in frames], axis=0),
        "frames_error_mask": np.stack([frame.error_values().reshape(8, 8).astype(np.uint8) for frame in frames], axis=0),
        "frames_error_codes": np.stack([frame.error_code_values().reshape(8, 8) for frame in frames], axis=0),
        "frames_error_reasons": np.stack([frame.error_reason_values().reshape(8, 8) for frame in frames], axis=0).astype("U96"),
        "frames_pga": np.stack([frame.pga_values().reshape(8, 8) for frame in frames], axis=0),
        "frames_pga_bypass": np.stack([frame.pga_bypass_values().reshape(8, 8).astype(np.uint8) for frame in frames], axis=0),
        "frame_seq": np.asarray([frame.seq for frame in frames], dtype=np.int64),
        "frame_time_seconds": np.asarray([frame.timeSeconds for frame in frames], dtype=np.float64),
        "frame_device_timestamp_us": np.asarray([_array_int_or_missing(frame.deviceTimestampUs) for frame in frames], dtype=np.int64),
        "frame_host_timestamp_utc": np.asarray([frame.hostReceivedUtc for frame in frames], dtype="U64"),
        "frame_host_monotonic_ns": np.asarray([_array_int_or_missing(frame.hostReceivedMonotonicNs) for frame in frames], dtype=np.int64),
        "frame_rows": np.asarray([frame.rows for frame in frames], dtype=np.int16),
        "frame_mode": np.asarray([frame.mode for frame in frames], dtype="U8"),
        "frame_unit": np.asarray([frame.unit for frame in frames], dtype="U8"),
        "frame_scale": np.asarray([frame.scale for frame in frames], dtype=np.int16),
        "frame_source": np.asarray([frame.source for frame in frames], dtype="U32"),
        "frame_generation": np.asarray([-1 if frame.generation is None else frame.generation for frame in frames], dtype=np.int64),
        "frame_request_id": np.asarray([-1 if frame.requestId is None else frame.requestId for frame in frames], dtype=np.int64),
        "frame_session_id": np.asarray([frame.sessionId for frame in frames], dtype="U64"),
        "frame_connection_generation": np.asarray([frame.connectionGeneration for frame in frames], dtype=np.int64),
        "frame_boot_id": np.asarray([_array_int_or_missing(frame.bootId) for frame in frames], dtype=np.int64),
        "frame_rows_generation": np.asarray([_array_int_or_missing(frame.rowsGeneration) for frame in frames], dtype=np.int64),
        "frame_rows_request_id": np.asarray([_array_int_or_missing(frame.rowsRequestId) for frame in frames], dtype=np.int64),
        "frame_mode_generation": np.asarray([_array_int_or_missing(frame.modeGeneration) for frame in frames], dtype=np.int64),
        "frame_mode_request_id": np.asarray([_array_int_or_missing(frame.modeRequestId) for frame in frames], dtype=np.int64),
        "frame_profile_generation": np.asarray([_array_int_or_missing(frame.profileGeneration) for frame in frames], dtype=np.int64),
        "frame_profile_request_id": np.asarray([_array_int_or_missing(frame.profileRequestId) for frame in frames], dtype=np.int64),
        "frames_row_modes": row_modes,
        "frames_row_units": np.asarray([frame.row_unit_values() for frame in frames], dtype="U8"),
        "frames_row_scales": np.asarray(
            [[-128 if value is None else value for value in frame.row_scale_values()] for frame in frames], dtype=np.int16
        ),
        "frame_wire_profiles": np.asarray([frame.wireRowProfile or "" for frame in frames], dtype="U8"),
        "frame_configured_profiles": np.asarray([_profile_text(frame.configuredRowProfile) for frame in frames], dtype="U8"),
        "frame_rail_valid": rail_valid,
        "frame_rail_fresh": rail_fresh,
        "frame_rail_age": np.asarray([_array_int_or_missing((frame.rail or {}).get("railAge")) for frame in frames], dtype=np.int64),
        "frame_avdd_uv": np.asarray([_array_int_or_missing(_rail_value(frame.rail or {}, "avddUv", "avdd")) for frame in frames], dtype=np.int64),
        "frame_avss_uv": np.asarray([_array_signed_int_or_missing(_rail_value(frame.rail or {}, "avssUv", "avss")) for frame in frames], dtype=np.int64),
        "frame_rail_span_uv": np.asarray([_array_int_or_missing(_rail_value(frame.rail or {}, "railSpanUv", "railSpan")) for frame in frames], dtype=np.int64),
        "frame_rail_boot_id": np.asarray([_array_int_or_missing((frame.rail or {}).get("bootId")) for frame in frames], dtype=np.int64),
        "frame_rail_source": np.asarray([str((frame.rail or {}).get("railSource") or "") for frame in frames], dtype="U32"),
        "frame_rail_reason": np.asarray([str((frame.rail or {}).get("railReason") or "") for frame in frames], dtype=object),
        "frame_firmware_session": np.asarray([frame.firmwareSession for frame in frames], dtype="U32"),
        "frame_config_revision": np.asarray([_array_int_or_missing(frame.configRevision) for frame in frames], dtype=np.int64),
        "frame_boundary_seq": np.asarray([_array_int_or_missing(frame.boundarySeq) for frame in frames], dtype=np.int64),
    }


def _arrays_to_frames(
    values: Any, valid: Any, fresh: Any, raw_fixed: Any, error_codes: Any, pga: Any,
    seq: Any, time_seconds: Any, rows: Any, modes: Any, units: Any, scales: Any, sources: Any,
    generations: Any, request_ids: Any, extras: dict[str, Any] | None = None,
) -> list[SessionFrame]:
    values_array = np.asarray(values, dtype=np.float64)
    valid_array = np.asarray(valid, dtype=bool)
    if values_array.ndim != 3 or values_array.shape[1:] != (8, 8):
        raise ValueError("frames physical values must have shape Nx8x8")
    if valid_array.shape != values_array.shape:
        raise ValueError("frames valid mask must match physical values")
    count = values_array.shape[0]
    frames: list[SessionFrame] = []
    for index in range(count):
        mode = _array_mode(modes, index)
        unit, default_scale = _mode_unit_scale(mode)
        generation = _array_optional_int(generations, index)
        request_id = _array_optional_int(request_ids, index)
        extra = extras or {}
        expected_array = _extra_value(extra, "frames_expected_mask", "expected_mask")
        acquired_array = _extra_value(extra, "frames_acquired_mask", "acquired_mask")
        fresh_known_array = _extra_value(extra, "frames_fresh_known_mask", "fresh_known_mask")
        expected_known_array = _extra_value(extra, "frames_expected_known_mask", "expected_known_mask")
        acquired_known_array = _extra_value(extra, "frames_acquired_known_mask", "acquired_known_mask")
        row_modes_array = _extra_value(extra, "frames_row_modes", "row_modes")
        parsed_row_modes = _array_row_strings(row_modes_array, index)
        frames.append(
            SessionFrame(
                seq=_int_value(seq[index] if index < len(seq) else index + 1, index + 1),
                timeSeconds=_float_value(time_seconds[index] if index < len(time_seconds) else index, float(index)),
                rows=_rows_value(rows[index] if index < len(rows) else 8, 8),
                valuesPf=values_array[index].reshape(64) if mode == "CAP" else np.full(64, np.nan),
                valid=valid_array[index].reshape(64),
                measurementMode=mode,
                unit=_array_string(units, index, unit),
                scale=_array_int(scales, index, default_scale),
                physicalValues=values_array[index].reshape(64),
                rawFixed=_array_matrix(raw_fixed, index, np.nan),
                fresh=_array_matrix(fresh, index, False).astype(bool),
                freshKnown=_array_matrix(fresh_known_array, index, fresh is not None).astype(bool),
                expected=_array_matrix(expected_array, index, False).astype(bool),
                acquired=_array_matrix(acquired_array, index, False).astype(bool),
                expectedKnown=_array_matrix(expected_known_array, index, expected_array is not None).astype(bool),
                acquiredKnown=_array_matrix(acquired_known_array, index, acquired_array is not None).astype(bool),
                error=_array_matrix(_extra_value(extra, "frames_error_mask", "error_mask"), index, False).astype(bool),
                errorCodes=_array_matrix(error_codes, index, -1).astype(np.int16),
                errorReasons=_array_matrix(_extra_value(extra, "frames_error_reasons", "error_reasons"), index, "").astype(object),
                pga=_array_matrix(pga, index, -1).astype(np.int16),
                pgaBypass=_array_matrix(_extra_value(extra, "frames_pga_bypass", "pga_bypass"), index, False).astype(bool),
                source=_array_string(sources, index, "history"),
                generation=generation,
                requestId=request_id,
                sessionId=_array_string(_extra_value(extra, "frame_session_id", "session_id"), index, ""),
                connectionGeneration=_array_int(_extra_value(extra, "frame_connection_generation", "connection_generation"), index, 0),
                bootId=_array_optional_int(_extra_value(extra, "frame_boot_id", "boot_id"), index),
                deviceTimestampUs=_array_optional_int(
                    _extra_value(extra, "frame_device_timestamp_us", "device_timestamp_us"), index
                ),
                hostReceivedUtc=_array_string(
                    _extra_value(extra, "frame_host_timestamp_utc", "host_timestamp_utc"), index, ""
                ),
                hostReceivedMonotonicNs=_array_optional_int(
                    _extra_value(extra, "frame_host_monotonic_ns", "host_monotonic_ns"), index
                ),
                frameKind=mode,
                rowsGeneration=_array_optional_int(_extra_value(extra, "frame_rows_generation", "rows_generation"), index),
                rowsRequestId=_array_optional_int(_extra_value(extra, "frame_rows_request_id", "rows_request_id"), index),
                modeGeneration=_array_optional_int(_extra_value(extra, "frame_mode_generation", "mode_generation"), index),
                modeRequestId=_array_optional_int(_extra_value(extra, "frame_mode_request_id", "mode_request_id"), index),
                profileGeneration=_array_optional_int(
                    _extra_value(extra, "frame_profile_generation", "profile_generation"), index
                ),
                profileRequestId=_array_optional_int(
                    _extra_value(extra, "frame_profile_request_id", "profile_request_id"), index
                ),
                configuredRowProfile=_array_profile(
                    _extra_value(extra, "frame_configured_profiles", "configured_profiles"), index, allow_none=False
                ),
                wireRowProfile=_array_optional_string(
                    _extra_value(extra, "frame_wire_profiles", "wire_profiles"), index
                ),
                rowModes=parsed_row_modes,
                rowUnits=_array_row_strings(_extra_value(extra, "frames_row_units", "row_units"), index),
                rowScales=_array_row_scales(_extra_value(extra, "frames_row_scales", "row_scales"), index),
                rail={
                    "railValid": bool(_array_int(_extra_value(extra, "frame_rail_valid", "rail_valid"), index, 0)),
                    "railFresh": bool(_array_int(_extra_value(extra, "frame_rail_fresh", "rail_fresh"), index, 0)),
                    "railAge": _array_optional_int(_extra_value(extra, "frame_rail_age", "rail_age"), index),
                    "avddUv": _array_optional_int(_extra_value(extra, "frame_avdd_uv", "avdd_uv"), index),
                    "avssUv": _array_optional_signed_int(_extra_value(extra, "frame_avss_uv", "avss_uv"), index),
                    "railSpanUv": _array_optional_int(
                        _extra_value(extra, "frame_rail_span_uv", "rail_span_uv"), index
                    ),
                    "bootId": _array_optional_int(_extra_value(extra, "frame_rail_boot_id", "rail_boot_id"), index),
                    "railSource": _array_string(_extra_value(extra, "frame_rail_source", "rail_source"), index, ""),
                    "railReason": _array_string(_extra_value(extra, "frame_rail_reason", "rail_reason"), index, ""),
                },
                firmwareSession=_array_string(
                    _extra_value(extra, "frame_firmware_session", "firmware_session"), index, ""
                ),
                configRevision=_array_optional_int(
                    _extra_value(extra, "frame_config_revision", "config_revision"), index
                ),
                boundarySeq=_array_optional_int(
                    _extra_value(extra, "frame_boundary_seq", "boundary_seq"), index
                ),
            )
        )
    if not frames:
        raise ValueError("session file contains no frames")
    return frames


def _h5_optional(handle: Any, name: str) -> Any:
    return handle[name][()] if name in handle else None


def _h5_group_dict(handle: Any, name: str) -> dict[str, Any]:
    if name not in handle:
        return {}
    return {str(key): item[()] for key, item in handle[name].items()}


def _array_matrix(value: Any, index: int, default: Any) -> np.ndarray:
    fallback = np.asarray(default if np.asarray(default).shape == (8, 8) else np.full((8, 8), default)).reshape(64)
    if value is None:
        return fallback
    array = np.asarray(value)
    # scipy.io.loadmat represents an all-empty MATLAB char array as (0, 0).
    # Empty error-reason matrices are semantically the supplied default, not
    # a missing frame, and must not make an otherwise lossless session fail.
    if array.size == 0 or array.ndim == 0 or index >= array.shape[0]:
        return fallback
    selected = array[index]
    if selected.size != 64:
        return fallback
    if selected.dtype.kind == "S" or (
        selected.dtype.kind == "O" and any(isinstance(item, bytes) for item in selected.flat)
    ):
        return np.asarray(
            [item.decode("utf-8", errors="replace") if isinstance(item, bytes) else item for item in selected.flat],
            dtype=object,
        ).reshape(64)
    return selected.reshape(64)


def _array_mode(value: Any, index: int) -> str:
    if value is None:
        return "CAP"
    flat = np.asarray(value).reshape(-1)
    raw = flat[index] if index < flat.size else "CAP"
    if isinstance(raw, bytes):
        raw = raw.decode("ascii", errors="ignore")
    raw_text = str(raw).strip("[]' ")
    return _mode_value(raw_text or "CAP")


def _array_string(value: Any, index: int, default: str) -> str:
    if value is None:
        return default
    flat = np.asarray(value).reshape(-1)
    raw = flat[index] if index < flat.size else default
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="replace")
    text = str(raw).strip("[]' ")
    return text or default


def _array_int(value: Any, index: int, default: int) -> int:
    if value is None:
        return default
    flat = np.asarray(value).reshape(-1)
    return _int_value(flat[index] if index < flat.size else default, default)


def _array_optional_int(value: Any, index: int) -> int | None:
    parsed = _array_int(value, index, -1)
    return None if parsed < 0 else parsed


def _array_optional_string(value: Any, index: int) -> str | None:
    text = _array_string(value, index, "")
    return text or None


def _array_profile(value: Any, index: int, *, allow_none: bool) -> tuple[str, ...] | None:
    text = _array_optional_string(value, index)
    return _optional_profile(text, allow_none=allow_none) if text else None


def _array_row_strings(value: Any, index: int) -> tuple[str, ...] | None:
    if value is None:
        return None
    array = np.asarray(value)
    if array.ndim < 2 or index >= array.shape[0]:
        return None
    output: list[str] = []
    for raw in array[index].reshape(-1)[:8]:
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", errors="replace")
        output.append(str(raw).strip("[]' "))
    return tuple(output) if len(output) == 8 else None


def _array_row_scales(value: Any, index: int) -> tuple[int | None, ...] | None:
    if value is None:
        return None
    array = np.asarray(value)
    if array.ndim < 2 or index >= array.shape[0]:
        return None
    values = tuple(int(raw) for raw in array[index].reshape(-1)[:8])
    if len(values) != 8:
        return None
    return tuple(None if item == -128 else item for item in values)


def _extra_value(extras: dict[str, Any], *names: str) -> Any:
    for name in names:
        if name in extras:
            return extras[name]
    return None


def _array_int_or_missing(value: Any) -> int:
    return -1 if value is None or value == "" else int(value)


def _array_signed_int_or_missing(value: Any) -> int:
    return SIGNED_INT_MISSING if value is None or value == "" else int(value)


def _array_optional_signed_int(value: Any, index: int) -> int | None:
    if value is None:
        return None
    flat = np.asarray(value).reshape(-1)
    if index >= flat.size:
        return None
    parsed = int(flat[index])
    return None if parsed == SIGNED_INT_MISSING else parsed
