from __future__ import annotations

import threading
from typing import Any

import numpy as np

from sensorarray_app.domain.models import CapacitanceFrame, MeasurementFrame, MixedMeasurementFrame, ResistanceFrame, VoltageFrame
from sensorarray_app.store.history_store import MatrixHistoryStore
from sensorarray_app.store.matrix_frame_builders import (
    append_committed_frame_to_history,
    make_homogeneous_snapshot,
    prepare_capacitance_commit,
    prepare_measurement_commit,
    prepare_mixed_commit,
)
from sensorarray_app.store.matrix_gate import MatrixGateMixin
from sensorarray_app.store.matrix_snapshot import (
    MODE_PRESENTATION,
    MatrixSnapshot,
    build_empty_snapshot,
    clone_matrix_snapshot,
)


class MatrixStore(MatrixGateMixin):
    """Thread-safe current matrix plus quantity-isolated history."""

    def __init__(self, history_capacity_frames: int = 18_000):
        self._lock = threading.RLock()
        self._revision = 0
        self._latest: MatrixSnapshot | None = None
        self._history = MatrixHistoryStore(history_capacity_frames)
        self._active_rows = 8
        self._geometry_known = False
        self._rows_generation: int | None = None
        self._rows_request_id: int | None = None
        self._rows_frame_seq: int | None = None
        self._applied_mode = "CAP"
        self._gate_generation: int | None = None
        self._gate_request_id: int | None = None
        self._gate_frame_seq: int | None = None
        self._row_modes: tuple[str, ...] = ("CAP",) * 8
        self._profile_generation: int | None = None
        self._profile_request_id: int | None = None
        self._profile_frame_seq: int | None = None
        self._connection_generation = 0
        self._boot_id: int | None = None
        self._resync_required = False
        self._quarantined_reason = ""
        self._domain_values = {
            "CAP": np.full((8, 8), np.nan, dtype=np.float64),
            "VOLT": np.full((8, 8), np.nan, dtype=np.float64),
            "RES": np.full((8, 8), np.nan, dtype=np.float64),
        }
        self.rejectedStaleGeneration = 0
        self.rejectedWrongMode = 0
        self.rejectedBeforeBoundary = 0

    @property
    def history(self) -> MatrixHistoryStore:
        return self._history

    @property
    def appliedMode(self) -> str:
        with self._lock:
            return self._applied_mode

    @property
    def resyncRequired(self) -> bool:
        with self._lock:
            return self._resync_required

    def add_capacitance(self, frame: CapacitanceFrame) -> bool:
        if not self._accept_identity(frame.connectionGeneration, frame.bootId):
            return False
        if not self._accept(
            "CAP",
            frame.rows,
            frame.seq,
            frame.generation,
            frame.requestId,
            modern=False,
        ):
            return False
        with self._lock:
            row_modes = self._row_modes
            profile_gen = self._profile_generation
            profile_rid = self._profile_request_id
        prepared = prepare_capacitance_commit(frame, row_modes, profile_gen, profile_rid)
        self._commit(
            prepared.snapshot,
            prepared.values64,
            prepared.valid64,
            prepared.fresh64,
            prepared.raw_fixed64,
            prepared.error_codes64,
            np.full(64, -1),
            frame,
        )
        return True

    def add_measurement(self, frame: MeasurementFrame) -> bool:
        if not self._accept_identity(frame.connectionGeneration, frame.bootId):
            return False
        if not self._accept(
            frame.mode,
            frame.rows,
            frame.seq,
            frame.generation,
            frame.requestId,
            modern=True,
        ):
            return False
        with self._lock:
            row_modes = self._row_modes
            profile_gen = self._profile_generation
            profile_rid = self._profile_request_id
        prepared = prepare_measurement_commit(frame, row_modes, profile_gen, profile_rid)
        self._commit(
            prepared.snapshot,
            prepared.values64,
            prepared.valid64,
            prepared.fresh64,
            prepared.raw_fixed64,
            prepared.error_codes64,
            prepared.pga64,
            frame,
        )
        return True

    def add_mixed(self, frame: MixedMeasurementFrame) -> bool:
        """Atomically store one complete typed MixedMeasurementFrame."""

        if not self._accept_identity(frame.connectionGeneration, frame.bootId):
            return False
        active_profile = tuple(frame.activeProfile)
        with self._lock:
            profile_list = list(self._row_modes)
        profile_list[: int(frame.rows)] = active_profile
        profile = tuple(profile_list)
        if not self._accept_mixed(
            int(frame.seq),
            int(frame.rows),
            int(frame.rowsGeneration),
            int(frame.rowsRequestId),
            active_profile,
            int(frame.profileGeneration),
            int(frame.profileRequestId),
        ):
            return False
        prepared = prepare_mixed_commit(frame, profile)
        self._commit(
            prepared.snapshot,
            prepared.values64,
            prepared.valid64,
            prepared.fresh64,
            prepared.raw_fixed64,
            prepared.error_codes64,
            prepared.pga64,
            frame,
        )
        return True

    def add_voltage(self, frame: VoltageFrame) -> None:
        values_uv = np.asarray(frame.valuesUv, dtype=np.float64).reshape(64)
        valid = np.asarray(frame.validMask, dtype=bool).reshape(64)
        self._add_legacy_flat("VOLT", frame.seq, frame.timestampUs, values_uv * 1e-6, values_uv, valid, frame.sessionGeneration)

    def add_resistance(self, frame: ResistanceFrame) -> None:
        values_ohm = np.asarray(frame.valuesOhm, dtype=np.float64).reshape(64)
        valid = np.asarray(frame.validMask, dtype=bool).reshape(64)
        self._add_legacy_flat("RES", frame.seq, frame.timestampUs, values_ohm, values_ohm, valid, frame.sessionGeneration)

    def snapshot(self) -> MatrixSnapshot:
        with self._lock:
            source = self._latest if self._latest is not None else self._empty_snapshot_locked()
            return clone_matrix_snapshot(source)

    def clear(self) -> None:
        with self._lock:
            self._revision += 1
            self._latest = None
            self._quarantined_reason = ""
            self._history.clear()
            for values in self._domain_values.values():
                values.fill(np.nan)

    def _make_snapshot(self, **kwargs: Any) -> MatrixSnapshot:
        with self._lock:
            return make_homogeneous_snapshot(
                row_modes=self._row_modes,
                profile_generation=self._profile_generation,
                profile_request_id=self._profile_request_id,
                **kwargs,
            )

    def _commit(
        self,
        snapshot: MatrixSnapshot,
        values: np.ndarray,
        valid: np.ndarray,
        fresh: np.ndarray,
        raw_fixed: np.ndarray,
        error_codes: np.ndarray,
        pga: np.ndarray,
        frame: Any,
    ) -> None:
        with self._lock:
            self._revision += 1
            self._active_rows = snapshot.activeRows
            self._geometry_known = True
            if isinstance(frame, MixedMeasurementFrame):
                self._rows_generation = int(frame.rowsGeneration)
                self._rows_request_id = int(frame.rowsRequestId)
            elif isinstance(frame, CapacitanceFrame):
                self._rows_generation = int(frame.generation)
                self._rows_request_id = int(frame.requestId)
            current_matrix = np.asarray(snapshot.matrix, dtype=np.float64)
            for row_index in range(snapshot.activeRows):
                row_mode = snapshot.rowModes[row_index]
                self._domain_values[row_mode][row_index, :] = current_matrix[row_index, :]
            self._row_modes = tuple(snapshot.rowModes)
            self._profile_generation = snapshot.profileGeneration
            self._profile_request_id = snapshot.profileRequestId
            committed = {
                **snapshot.__dict__,
                "revision": self._revision,
                "capValues": self._domain_values["CAP"].copy(),
                "voltValues": self._domain_values["VOLT"].copy(),
                "resValues": self._domain_values["RES"].copy(),
            }
            self._latest = MatrixSnapshot(**committed)
            self._quarantined_reason = ""
            append_committed_frame_to_history(
                self._history,
                snapshot,
                values,
                valid,
                fresh,
                raw_fixed,
                error_codes,
                pga,
                frame,
            )

    def _add_legacy_flat(
        self,
        mode: str,
        seq: int,
        timestamp_us: int,
        values: np.ndarray,
        raw_fixed: np.ndarray,
        valid: np.ndarray,
        session_generation: int,
    ) -> None:
        self.apply_measurement_mode(mode, None, None, None)
        fresh = np.zeros(64, dtype=bool)
        snapshot = self._make_snapshot(
            mode=mode,
            rows=8,
            seq=seq,
            timestamp_us=timestamp_us,
            values=values,
            raw_pf=np.full(64, np.nan),
            raw_fixed=raw_fixed,
            valid=valid,
            fresh=fresh,
            error_codes=np.full(64, -1),
            error_reasons=np.full(64, "", dtype=object),
            pga=np.full(64, -1),
            session_generation=session_generation,
            firmware_generation=None,
            request_id=None,
            source_transport="legacy",
            raw_header="",
            raw_trailer="",
            diagnostics={"legacy": True},
        )
        self._commit(snapshot, values, valid, fresh, raw_fixed, np.full(64, -1), np.full(64, -1), None)

    def _empty_snapshot_locked(self) -> MatrixSnapshot:
        return build_empty_snapshot(
            revision=self._revision,
            applied_mode=self._applied_mode,
            active_rows=self._active_rows,
            gate_generation=self._gate_generation,
            gate_request_id=self._gate_request_id,
            row_modes=self._row_modes,
            profile_generation=self._profile_generation,
            profile_request_id=self._profile_request_id,
            domain_values=self._domain_values,
            connection_generation=self._connection_generation,
            boot_id=self._boot_id,
            quarantined_reason=self._quarantined_reason,
        )


__all__ = ["MODE_PRESENTATION", "MatrixSnapshot", "MatrixStore"]
