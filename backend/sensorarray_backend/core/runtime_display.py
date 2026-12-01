from __future__ import annotations

import time
from typing import Any

import numpy as np

from sensorarray_app.domain.models import DisplayMode
from sensorarray_app.domain.selection import correct_selection
from sensorarray_backend.core.history import history_payload


class RuntimeDisplayOffsetsMixin:
    def update_display_settings(self, payload: dict[str, Any]) -> dict[str, Any]:
        if "displayMode" in payload and payload["displayMode"] is not None:
            mode = str(payload["displayMode"])
            if mode == "absolute_c":
                mode = "absolute_pf"
            self.set_display_mode(mode)
        if "measurementDomain" in payload and payload["measurementDomain"] is not None:
            self.ui.measurementDomain = str(payload["measurementDomain"])
        if "showCellText" in payload and payload["showCellText"] is not None:
            self.ui.cellText = bool(payload["showCellText"])
        if "pauseDisplay" in payload and payload["pauseDisplay"] is not None:
            self.ui.paused = bool(payload["pauseDisplay"])
        if "freezeColor" in payload and payload["freezeColor"] is not None:
            freeze = bool(payload["freezeColor"])
            if freeze and not self.ui.freezeColor:
                self._frozenColourRanges = dict(self._resolvedColourRanges)
            elif not freeze:
                self._frozenColourRanges = {domain: (None, None) for domain in self._frozenColourRanges}
            self.ui.freezeColor = freeze
        if "unitMode" in payload and payload["unitMode"] is not None:
            self.ui.unitMode = str(payload["unitMode"])
        if "voltageReference" in payload and payload["voltageReference"] is not None:
            reference = str(payload["voltageReference"]).strip().lower()
            if reference not in {"ground", "vss_relative", "rail_normalized"}:
                raise ValueError("voltageReference must be ground, vss_relative, or rail_normalized")
            self.ui.voltageReference = reference
        if "circuitOffsetPf" in payload and payload["circuitOffsetPf"] is not None:
            offset = _finite_float(payload["circuitOffsetPf"], "circuitOffsetPf")
            if offset != self.ui.circuitOffsetPf:
                self.ui.circuitOffsetPf = offset
                self.registry.cap.circuit_offset_pf = offset
                self.invalidate_baseline("circuit offset changed")
        if any(key in payload for key in ("displayMode", "circuitOffsetPf", "voltageReference")):
            self.record_display_operation("DISPLAY_SETTINGS")
        return self.display_payload()

    def set_display_mode(self, mode: str) -> None:
        selected = DisplayMode(mode)
        snapshot = self.matrixStore.snapshot()
        has_cap_rows = any(row_mode == "CAP" for row_mode in snapshot.rowModes[: snapshot.activeRows])
        if selected == DisplayMode.DELTA_PERCENT and not has_cap_rows:
            raise ValueError("Delta C/C0 is available when an active row uses CAP.")
        if selected == DisplayMode.DELTA_PERCENT and self.ui.baseline is None:
            self.ui.pendingDisplayMode = DisplayMode.DELTA_PERCENT
            self.capture_baseline()
            return
        self.ui.pendingDisplayMode = None
        self.ui.displayMode = selected if self.ui.baseline is not None or selected == DisplayMode.ABSOLUTE_C else DisplayMode.ABSOLUTE_C

    def baseline_action(self, action: str) -> dict[str, Any]:
        if action == "capture":
            self.capture_baseline()
        elif action == "reset":
            self.reset_baseline()
        elif action == "cancel":
            self.cancel_baseline()
        else:
            raise ValueError("baseline action must be capture, reset, or cancel")
        self.record_display_operation("BASELINE_ACTION", action=action)
        return self.baseline_payload()

    def current_selection_payload(self, active_rows: int | None = None) -> dict[str, Any]:
        if active_rows is None:
            active_rows = self.matrixStore.snapshot().activeRows
        with self._lock:
            selection, corrected = self._correct_selection_locked(int(active_rows))
            if corrected:
                self._host_log("Selection", "warning", "selection corrected after ROWS change")
            return selection.to_payload()

    def baseline_payload(self) -> dict[str, Any]:
        session = self._baseline_session
        now_ns = time.monotonic_ns()
        return {
            "ok": True,
            "status": self.baseline_status_code(),
            "label": self.ui.baselineStatus,
            "invalidReason": self.ui.baselineInvalidReason,
            "progress": session.progress(now_ns) if session else 0.0,
            "ready": self.ui.baseline is not None,
            "validCells": int(self.ui.baseline.validMask.sum()) if self.ui.baseline else 0,
            "frameCount": session.frameCount if session else (self.ui.baseline.frameCount if self.ui.baseline else 0),
            "rejectedFrameCount": session.rejectedFrameCount if session else (self.ui.baseline.rejectedFrameCount if self.ui.baseline else 0),
            "pendingDisplayMode": self.ui.pendingDisplayMode.value if self.ui.pendingDisplayMode else None,
        }

    def display_payload(self) -> dict[str, Any]:
        return {
            "ok": True,
            "displayMode": self.ui.displayMode.value,
            "pendingDisplayMode": self.ui.pendingDisplayMode.value if self.ui.pendingDisplayMode else None,
            "measurementDomain": self.ui.measurementDomain,
            "showCellText": self.ui.cellText,
            "pauseDisplay": self.ui.paused,
            "freezeColor": self.ui.freezeColor,
            "unitMode": self.ui.unitMode,
            "voltageReference": self.ui.voltageReference,
            "circuitOffsetPf": self.ui.circuitOffsetPf,
            "trendLatestN": self.ui.trendLatestN,
            "baselineStatus": self.baseline_payload(),
        }

    def set_trend_latest_n(self, latest_n: int) -> dict[str, Any]:
        latest = int(latest_n)
        if latest <= 0:
            latest = 0
        else:
            latest = min(latest, self.matrixStore.history.capacity)
        self.ui.trendLatestN = latest
        return history_payload(self, latest_n=latest)

    def offsets_payload(self) -> list[list[float]]:
        return super().offsets_payload()

    def get_offsets_payload(self) -> dict[str, Any]:
        return {"ok": True, "offsetsPf": self.offsets_payload()}

    def set_offset_cell(self, row: int, col: int, offset_pf: float) -> dict[str, Any]:
        row_index, col_index = _cell_indices(row, col)
        offsets = self.user_offsets_array()
        offsets[row_index, col_index] = _finite_float(offset_pf, "offsetPf")
        self._commit_offsets(offsets, "cell offset changed", "OFFSET_SET_CELL", row=row, col=col)
        return self.get_offsets_payload()

    def set_offsets_bulk(self, offsets_pf: list[list[float]]) -> dict[str, Any]:
        offsets = _validate_offsets_matrix(offsets_pf)
        self._commit_offsets(offsets, "cell offset changed", "OFFSET_SET_BULK")
        return self.get_offsets_payload()

    def clear_offsets(self, scope: str, row: int | None = None, col: int | None = None) -> dict[str, Any]:
        offsets = self.user_offsets_array()
        normalized_scope = _normalize_scope(scope)
        if normalized_scope == "all":
            offsets[:, :] = 0.0
        elif normalized_scope == "row":
            if row is None:
                raise ValueError("row is required for row scope")
            row_index = _row_index(row)
            offsets[row_index, :] = 0.0
        else:
            if row is None or col is None:
                raise ValueError("row and col are required for cell scope")
            row_index, col_index = _cell_indices(row, col)
            offsets[row_index, col_index] = 0.0
        self._commit_offsets(offsets, "cell offset changed", "OFFSET_CLEAR", scope=scope, row=row, col=col)
        return self.get_offsets_payload()

    def zero_current_offsets(self, scope: str, row: int | None = None, col: int | None = None) -> dict[str, Any]:
        snapshot = self.matrixStore.snapshot()
        cap_rows = np.asarray([mode == "CAP" for mode in snapshot.rowModes], dtype=bool)
        active_rows = np.arange(8) < int(snapshot.activeRows)
        if not bool(np.any(cap_rows & active_rows)):
            raise ValueError("Capacitance offsets are available when an active row uses CAP.")
        corrected = np.asarray(snapshot.matrix, dtype=np.float64)
        valid = (
            np.asarray(snapshot.valid, dtype=bool)
            & np.asarray(snapshot.fresh, dtype=bool)
            & ~np.asarray(snapshot.error, dtype=bool)
            & np.isfinite(corrected)
            & cap_rows.reshape(8, 1)
            & active_rows.reshape(8, 1)
        )
        if snapshot.seq is None:
            raise ValueError("no capacitance frame yet")
        offsets = self.user_offsets_array()
        normalized_scope = _normalize_scope(scope)
        changed = 0
        if normalized_scope == "all":
            mask = valid
            offsets[mask] = corrected[mask]
            changed = int(mask.sum())
        elif normalized_scope == "row":
            if row is None:
                raise ValueError("row is required for row scope")
            row_index = _row_index(row)
            if not cap_rows[row_index] or not active_rows[row_index]:
                raise ValueError("selected row is not an active capacitance row")
            mask = valid[row_index, :]
            offsets[row_index, mask] = corrected[row_index, mask]
            changed = int(mask.sum())
        else:
            if row is None or col is None:
                raise ValueError("row and col are required for cell scope")
            row_index, col_index = _cell_indices(row, col)
            if not cap_rows[row_index] or not active_rows[row_index]:
                raise ValueError("selected cell is not in an active capacitance row")
            if not bool(valid[row_index, col_index]):
                raise ValueError("selected cell has no valid current value")
            offsets[row_index, col_index] = corrected[row_index, col_index]
            changed = 1
        self._commit_offsets(offsets, "cell offset changed", "OFFSET_ZERO", scope=normalized_scope, row=row, col=col, sampledFrameSeq=snapshot.seq, changedCells=changed)
        payload = self.get_offsets_payload()
        payload["changedCells"] = changed
        return payload

    def _commit_offsets(self, offsets: np.ndarray, reason: str, kind: str, **detail: object) -> None:
        with self._lock:
            current = self.user_offsets_array()
            changed = not np.array_equal(current, offsets)
            if changed:
                self.ui.userOffsetsPf = [[float(value) for value in row] for row in offsets.reshape(8, 8)]
                if self.ui.baseline is not None or self._baseline_session is not None:
                    self.invalidate_baseline(reason)
                    self._host_log("Display", "warning", f"Baseline invalid: {reason}")
            self.record_display_operation(kind, previousOffsetsPf=current.reshape(8, 8).tolist(), changed=changed, **detail)

    def _voltage_colour_domain(self) -> str:
        ref = str(getattr(self.ui, "voltageReference", "ground") or "ground").strip().lower()
        if ref in {"ground", "vss_relative", "rail_normalized"}:
            return f"voltage_{ref}"
        return "voltage"

    def color_range(
        self,
        matrix: np.ndarray,
        valid_mask: np.ndarray | None = None,
        domain: str | None = None,
    ) -> tuple[float | None, float | None]:
        """Compatibility wrapper around the authoritative domain algorithm."""

        if domain is None:
            current = self.matrixStore.snapshot()
            if current.mode == "CAP":
                domain = "cap_delta" if self.ui.displayMode == DisplayMode.DELTA_PERCENT else "cap_absolute"
            elif current.mode == "VOLT":
                domain = self._voltage_colour_domain()
            elif current.mode == "RES":
                domain = "resistance"
            else:
                domain = "cap_absolute"
        return self._colour_range_for_domain(domain, matrix, valid_mask)

    def colour_ranges(
        self,
        matrix_snapshot: Any,
        display_matrix: np.ndarray,
        usable_mask: np.ndarray,
    ) -> dict[str, dict[str, float | bool | None]]:
        active_rows = max(1, min(8, int(matrix_snapshot.activeRows)))
        active_mask = np.zeros((8, 8), dtype=bool)
        active_mask[:active_rows, :] = True
        usable = np.asarray(usable_mask, dtype=bool).reshape(8, 8) & active_mask
        row_modes = tuple(matrix_snapshot.rowModes)
        output: dict[str, dict[str, float | bool | None]] = {}
        cap_domain = "cap_delta" if self.ui.displayMode == DisplayMode.DELTA_PERCENT else "cap_absolute"
        volt_domain = self._voltage_colour_domain()
        for mode, domain in (("CAP", cap_domain), ("VOLT", volt_domain), ("RES", "resistance")):
            mode_mask = np.zeros((8, 8), dtype=bool)
            for row_index in range(active_rows):
                if row_modes[row_index] == mode:
                    mode_mask[row_index, :] = True
            minimum, maximum = self._colour_range_for_domain(domain, display_matrix, usable & mode_mask)
            output[domain] = {
                "min": minimum,
                "max": maximum,
                "frozen": bool(self.ui.freezeColor),
            }
        output["voltage"] = dict(output[volt_domain])
        # Always expose all typed domains; absent domains receive a
        # deterministic cold-start or their own previous nondegenerate range.
        for domain in (
            "cap_absolute",
            "cap_delta",
            "voltage",
            "voltage_ground",
            "voltage_vss_relative",
            "voltage_rail_normalized",
            "resistance",
        ):
            if domain in output:
                continue
            minimum, maximum = self._colour_range_for_domain(domain, np.empty(0), np.empty(0, dtype=bool))
            output[domain] = {"min": minimum, "max": maximum, "frozen": bool(self.ui.freezeColor)}
        return output

    def _colour_range_for_domain(
        self,
        domain: str,
        matrix: np.ndarray,
        valid_mask: np.ndarray | None,
    ) -> tuple[float, float]:
        if domain not in self._lastColourRanges:
            raise ValueError(f"unknown colour domain: {domain}")
        cached = self._lastColourRanges[domain]
        frozen = self._frozenColourRanges[domain]
        if self.ui.freezeColor and frozen != (None, None):
            return float(frozen[0]), float(frozen[1])
        values = np.asarray(matrix, dtype=np.float64)
        valid = np.isfinite(values)
        if valid_mask is not None:
            valid &= np.asarray(valid_mask, dtype=bool).reshape(values.shape)
        finite = values[valid]
        symmetric = domain in {"cap_delta", "voltage", "voltage_ground"} or (
            domain == "voltage_vss_relative"
            and (finite.size == 0 or float(np.max(finite)) == float(np.min(finite)))
        )
        if finite.size:
            minimum = float(np.min(finite))
            maximum = float(np.max(finite))
            if maximum > minimum:
                if symmetric:
                    extent_minimum = 0.5 if domain == "cap_delta" else 0.001
                    extent = max(abs(minimum), abs(maximum), extent_minimum)
                    result = (-extent, extent)
                else:
                    padding = (maximum - minimum) * 0.02
                    result = (minimum - padding, maximum + padding)
                self._lastColourRanges[domain] = result
                return self._remember_colour_range(domain, result)
        if cached != (None, None):
            result = (float(cached[0]), float(cached[1]))
            return self._remember_colour_range(domain, result)
        value = float(finite[0]) if finite.size else 0.0
        if symmetric:
            extent_minimum = 0.5 if domain == "cap_delta" else 0.001
            extent = max(abs(value) * 1.05, extent_minimum)
            result = (-extent, extent)
            return self._remember_colour_range(domain, result)
        minimum_extent = 0.001 if domain == "voltage_vss_relative" else 1.0
        if value > 0:
            result = (0.0, max(value * 1.05, minimum_extent))
            return self._remember_colour_range(domain, result)
        if value < 0:
            result = (min(value * 1.05, -minimum_extent), 0.0)
            return self._remember_colour_range(domain, result)
        result = (0.0, minimum_extent)
        return self._remember_colour_range(domain, result)

    def _remember_colour_range(self, domain: str, result: tuple[float, float]) -> tuple[float, float]:
        self._resolvedColourRanges[domain] = result
        if self.ui.freezeColor and self._frozenColourRanges[domain] == (None, None):
            self._frozenColourRanges[domain] = result
        return result

    def _measurement_mode_visual_reset(self) -> None:
        # Ranges are isolated by physical domain, so a mode switch cannot
        # contaminate the next quantity and no global reset is needed.
        return None

    def _correct_selection_locked(self, active_rows: int):
        selection, corrected = correct_selection(self.ui.selection, active_rows, self.ui.selectionRevision + 1)
        if corrected:
            self.ui.selection = selection
            self.ui.selectionRevision = selection.selectionRevision
        return selection, corrected


def _row_index(row: int) -> int:
    index = int(row) - 1
    if not (0 <= index < 8):
        raise ValueError("row must be 1..8")
    return index


def _cell_indices(row: int, col: int) -> tuple[int, int]:
    row_index = _row_index(row)
    col_index = int(col) - 1
    if not (0 <= col_index < 8):
        raise ValueError("col must be 1..8")
    return row_index, col_index


def _finite_float(value: Any, name: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a number") from exc
    if not np.isfinite(number):
        raise ValueError(f"{name} must be finite")
    return number


def _validate_offsets_matrix(offsets_pf: list[list[float]]) -> np.ndarray:
    offsets = np.asarray(offsets_pf, dtype=np.float64)
    if offsets.shape != (8, 8):
        raise ValueError("offsetsPf must be an 8x8 matrix")
    if not np.isfinite(offsets).all():
        raise ValueError("offsetsPf must contain only finite numbers")
    return offsets


def _normalize_scope(scope: str) -> str:
    normalized = str(scope or "cell").lower()
    if normalized not in {"cell", "row", "all"}:
        raise ValueError("scope must be cell, row, or all")
    return normalized
