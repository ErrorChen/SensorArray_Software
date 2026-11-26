"""Shared derived-voltage transform helpers for snapshot, display, and trend history."""

from __future__ import annotations

from typing import Any

import numpy as np

VOLTAGE_REFERENCES = frozenset({"ground", "vss_relative", "rail_normalized"})
_SIGNED_INT_MISSING = np.iinfo(np.int64).min


def normalise_voltage_reference(reference: str | None) -> str:
    value = str(reference or "ground").strip().lower()
    return value if value in VOLTAGE_REFERENCES else "ground"


def rail_boot_matches_frame(frame_boot_id: int | None, rail_boot_id: int | None) -> bool:
    if frame_boot_id is None or rail_boot_id is None:
        return False
    return int(frame_boot_id) >= 0 and int(rail_boot_id) == int(frame_boot_id)


def transform_voltage_matrix(
    ground_matrix: np.ndarray,
    *,
    frame_boot_id: int | None,
    rail: dict[str, Any],
    reference: str = "ground",
) -> dict[str, Any]:
    """Compute ground, VSS-relative, rail-normalized, and display voltage matrices."""

    ground = np.asarray(ground_matrix, dtype=np.float64)
    ref = normalise_voltage_reference(reference)
    avdd_uv = rail.get("avddUv")
    avss_uv = rail.get("avssUv")
    same_boot = rail_boot_matches_frame(frame_boot_id, rail.get("bootId"))
    rail_usable = bool(
        rail.get("valid")
        and rail.get("fresh")
        and same_boot
        and avdd_uv is not None
        and avss_uv is not None
        and np.isfinite(avdd_uv)
        and np.isfinite(avss_uv)
        and float(avdd_uv) > float(avss_uv)
    )
    vss_relative = np.full(ground.shape, np.nan, dtype=np.float64)
    normalized = np.full(ground.shape, np.nan, dtype=np.float64)
    if rail_usable:
        avdd_v = float(avdd_uv) * 1e-6
        avss_v = float(avss_uv) * 1e-6
        span = avdd_v - avss_v
        if np.isfinite(span) and span > 0.0:
            vss_relative = ground - avss_v
            normalized = vss_relative / span
        else:
            rail_usable = False
    if ref == "vss_relative":
        display = vss_relative.copy()
    elif ref == "rail_normalized":
        display = normalized * 100.0
    else:
        display = ground.copy()
    return {
        "ground": ground,
        "vssRelative": vss_relative,
        "railNormalised": normalized,
        "display": display,
        "derivedValid": rail_usable,
        "railBootMatchesFrame": same_boot,
    }


def transform_voltage_history(
    values: np.ndarray,
    valid: np.ndarray,
    history_slice: Any,
    *,
    reference: str = "ground",
) -> tuple[np.ndarray, np.ndarray, str]:
    """Apply the selected voltage reference identically across trend history points."""

    ref = normalise_voltage_reference(reference)
    if ref == "ground":
        return values, valid, "V"
    out_values = np.full(values.shape, np.nan, dtype=np.float64)
    out_valid = np.asarray(valid, dtype=bool).copy()
    frame_count = len(history_slice.seq)
    for idx in range(frame_count):
        frame_boot = int(history_slice.bootIds[idx])
        rail_boot = int(history_slice.railBootIds[idx])
        avdd = int(history_slice.avddUv[idx])
        avss = int(history_slice.avssUv[idx])
        usable_rail = bool(
            bool(history_slice.railValid[idx])
            and bool(history_slice.railFresh[idx])
            and frame_boot >= 0
            and rail_boot == frame_boot
            and avdd >= 0
            and avss != _SIGNED_INT_MISSING
            and avdd > avss
        )
        if not usable_rail:
            out_valid[idx, :] = False
            continue
        avss_v = float(avss) * 1e-6
        span_v = float(avdd - avss) * 1e-6
        relative = values[idx, :] - avss_v
        transformed = relative if ref == "vss_relative" else (relative / span_v) * 100.0
        out_values[idx, :] = transformed
        out_valid[idx, :] &= np.isfinite(transformed)
    return out_values, out_valid, "%" if ref == "rail_normalized" else "V"
