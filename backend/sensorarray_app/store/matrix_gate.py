from __future__ import annotations

from typing import Any

from sensorarray_app.domain.models import MeasurementFrame
from sensorarray_app.store.matrix_snapshot import (
    MatrixSnapshot,
    _normalize_mode,
    _normalize_row_modes,
)


class MatrixGateMixin:
    """Authoritative generation, sequence, geometry & boot-identity gate state machine."""

    def apply_measurement_mode(
        self,
        mode: str,
        generation: int | None,
        request_id: int | None,
        frame_seq: int | None,
    ) -> None:
        normalized = _normalize_mode(mode)
        with self._lock:
            changed = normalized != self._applied_mode
            self._applied_mode = normalized
            self._gate_generation = generation
            self._gate_request_id = request_id
            self._gate_frame_seq = frame_seq
            self._row_modes = (normalized,) * 8
            # MAPP.gen is the MeasurementMode generation. Firmware also
            # advances RowModeProfile for MODE=set-all, but does not publish
            # that independent counter in MAPP. Preserve it as unknown.
            self._profile_generation = None
            self._profile_request_id = request_id
            self._profile_frame_seq = frame_seq
            self._revision += 1
            if changed:
                self._latest = None
                self._quarantined_reason = "WAITING_FOR_AUTHORITATIVE_FRAME"

    def apply_row_modes(
        self,
        modes: Any,
        generation: int | None,
        request_id: int | None,
        frame_seq: int | None,
    ) -> None:
        normalized = _normalize_row_modes(modes)
        with self._lock:
            changed = normalized != self._row_modes
            self._row_modes = normalized
            self._profile_generation = generation
            self._profile_request_id = request_id
            self._profile_frame_seq = frame_seq

            homogeneous_mode = normalized[0] if len(set(normalized)) == 1 else None
            if homogeneous_mode is not None:
                changed = changed or homogeneous_mode != self._applied_mode
                self._applied_mode = homogeneous_mode
                if request_id is not None:
                    if self._gate_request_id != request_id:
                        self._gate_generation = None
                    self._gate_request_id = request_id
                if frame_seq is not None:
                    self._gate_frame_seq = frame_seq
            self._revision += 1
            if changed:
                self._latest = None
                self._quarantined_reason = "WAITING_FOR_AUTHORITATIVE_FRAME"

    def apply_rows(
        self,
        rows: int,
        generation: int | None,
        request_id: int | None,
        frame_seq: int | None,
    ) -> None:
        """Arm the authoritative geometry identity after a matching RAPP."""

        if not 1 <= int(rows) <= 8:
            raise ValueError("rows must be 1..8")
        with self._lock:
            changed = int(rows) != self._active_rows
            self._active_rows = int(rows)
            self._geometry_known = True
            self._rows_generation = generation
            self._rows_request_id = request_id
            self._rows_frame_seq = frame_seq

            homogeneous_mode = self._row_modes[0] if len(set(self._row_modes)) == 1 else None
            if homogeneous_mode is not None:
                changed = changed or homogeneous_mode != self._applied_mode
                self._applied_mode = homogeneous_mode
            self._revision += 1
            if changed:
                self._latest = None

    def sync_measurement_mode_from_frame(self, frame: MeasurementFrame) -> None:
        """Synchronise after attaching to a device already streaming V/R."""

        self.apply_measurement_mode(frame.mode, frame.generation, frame.requestId, frame.seq)

    def reset_session(self) -> None:
        """Start a host transport session without inventing a device boot."""

        with self._lock:
            self._revision += 1
            self._geometry_known = False
            self._rows_generation = None
            self._rows_request_id = None
            self._rows_frame_seq = None
            self._gate_generation = None
            self._gate_request_id = None
            self._gate_frame_seq = None
            self._profile_generation = None
            self._profile_request_id = None
            self._profile_frame_seq = None
            self._resync_required = True
            self._quarantined_reason = "WAITING_FOR_DEVICE_RESYNC"
            if self._latest is not None:
                self._latest = MatrixSnapshot(
                    **{
                        **self._latest.__dict__,
                        "revision": self._revision,
                        "quarantinedReason": "WAITING_FOR_DEVICE_RESYNC",
                    }
                )

    def begin_connection(self, connection_generation: int) -> None:
        """Start a physical link epoch while preserving experiment history."""

        with self._lock:
            self._connection_generation = int(connection_generation)
            self._resync_required = True
            self._quarantine_locked("WAITING_FOR_DEVICE_RESYNC")

    def complete_resync(
        self,
        *,
        mode: str,
        rows: int,
        row_modes: Any,
        rows_generation: int | None,
        rows_request_id: int | None,
        rows_frame_seq: int | None,
        mode_generation: int | None,
        mode_request_id: int | None,
        profile_generation: int | None,
        profile_request_id: int | None,
    ) -> None:
        """Install a complete STATE/ROWS/ROWMODES snapshot atomically enough
        for subsequent frame gating, then admit the next authoritative frame.
        """

        self.apply_measurement_mode(mode, mode_generation, mode_request_id, None)
        self.apply_rows(rows, rows_generation, rows_request_id, rows_frame_seq)
        self.apply_row_modes(row_modes, profile_generation, profile_request_id, None)
        with self._lock:
            self._resync_required = False
            self._quarantined_reason = "WAITING_FOR_AUTHORITATIVE_FRAME"

    def observe_device_reboot(self, new_boot_id: int) -> None:
        """Clear boot-scoped gates while retaining experiment history."""

        with self._lock:
            self._revision += 1
            self._geometry_known = False
            self._rows_generation = None
            self._rows_request_id = None
            self._rows_frame_seq = None
            self._gate_generation = None
            self._gate_request_id = None
            self._gate_frame_seq = None
            self._profile_generation = None
            self._profile_request_id = None
            self._profile_frame_seq = None
            self._boot_id = int(new_boot_id)
            self._resync_required = True
            self._quarantined_reason = "DEVICE_REBOOT_RESYNC"
            if self._latest is not None:
                self._latest = MatrixSnapshot(
                    **{
                        **self._latest.__dict__,
                        "revision": self._revision,
                        "bootId": int(new_boot_id),
                        "quarantinedReason": "DEVICE_REBOOT_RESYNC",
                    }
                )

    def observe_boot_identity(self, boot_id: int) -> None:
        with self._lock:
            self._boot_id = int(boot_id)

    def set_active_rows_for_display(self, rows: int) -> None:
        if not (1 <= int(rows) <= 8):
            raise ValueError("rows must be 1..8")
        with self._lock:
            self._active_rows = int(rows)
            self._geometry_known = True
            self._rows_generation = None
            self._rows_request_id = None
            self._rows_frame_seq = None
            self._revision += 1

    def _accept(
        self,
        mode: str,
        rows: int,
        seq: int,
        generation: int | None,
        request_id: int | None,
        *,
        modern: bool,
    ) -> bool:
        normalized = _normalize_mode(mode)
        with self._lock:
            if self._resync_required:
                self._quarantine_locked("WAITING_FOR_DEVICE_RESYNC")
                return False
            homogeneous_mode = self._row_modes[0] if len(set(self._row_modes)) == 1 else None
            if homogeneous_mode is None or normalized != homogeneous_mode or normalized != self._applied_mode:
                self.rejectedWrongMode += 1
                self._quarantine_locked("WAITING_FOR_RMAPP" if self._profile_request_id is not None else "STALE_PROFILE")
                return False
            if self._geometry_known and int(rows) != self._active_rows:
                self.rejectedWrongMode += 1
                self._quarantine_locked("STALE_PROFILE")
                return False
            if self._rows_frame_seq is not None and int(seq) < self._rows_frame_seq:
                self.rejectedBeforeBoundary += 1
                self._quarantine_locked("GENERATION_MISMATCH")
                return False
            if self._gate_frame_seq is not None and int(seq) < self._gate_frame_seq:
                self.rejectedBeforeBoundary += 1
                self._quarantine_locked("GENERATION_MISMATCH")
                return False
            if not modern and self._rows_generation is not None and generation != self._rows_generation:
                self.rejectedStaleGeneration += 1
                self._quarantine_locked("GENERATION_MISMATCH")
                return False
            if not modern and self._rows_request_id is not None and request_id != self._rows_request_id:
                self.rejectedStaleGeneration += 1
                self._quarantine_locked("GENERATION_MISMATCH")
                return False
            if modern and self._gate_generation is not None and generation != self._gate_generation:
                self.rejectedStaleGeneration += 1
                self._quarantine_locked("GENERATION_MISMATCH")
                return False
            if modern and self._gate_request_id is not None and request_id != self._gate_request_id:
                self.rejectedStaleGeneration += 1
                self._quarantine_locked("GENERATION_MISMATCH")
                return False
            return True

    def _accept_mixed(
        self,
        seq: int,
        rows: int,
        rows_generation: int,
        rows_request_id: int,
        profile: tuple[str, ...],
        generation: int,
        request_id: int,
    ) -> bool:
        with self._lock:
            if self._resync_required:
                self._quarantine_locked("WAITING_FOR_DEVICE_RESYNC")
                return False
            if self._geometry_known and rows != self._active_rows:
                self.rejectedWrongMode += 1
                self._quarantine_locked("STALE_PROFILE")
                return False
            if self._rows_frame_seq is not None and seq < self._rows_frame_seq:
                self.rejectedBeforeBoundary += 1
                self._quarantine_locked("GENERATION_MISMATCH")
                return False
            if self._rows_generation is not None and rows_generation != self._rows_generation:
                self.rejectedStaleGeneration += 1
                self._quarantine_locked("GENERATION_MISMATCH")
                return False
            if self._rows_request_id is not None and rows_request_id != self._rows_request_id:
                self.rejectedStaleGeneration += 1
                self._quarantine_locked("GENERATION_MISMATCH")
                return False
            if tuple(profile[:rows]) != tuple(self._row_modes[:rows]):
                self.rejectedWrongMode += 1
                self._quarantine_locked("STALE_PROFILE")
                return False
            if self._profile_frame_seq is not None and int(seq) < self._profile_frame_seq:
                self.rejectedBeforeBoundary += 1
                self._quarantine_locked("GENERATION_MISMATCH")
                return False
            if self._profile_generation is not None and generation != self._profile_generation:
                self.rejectedStaleGeneration += 1
                self._quarantine_locked("GENERATION_MISMATCH")
                return False
            if self._profile_request_id is not None and request_id != self._profile_request_id:
                self.rejectedStaleGeneration += 1
                self._quarantine_locked("GENERATION_MISMATCH")
                return False
            return True

    def _identity_reject_reason(self, frame_connection: int | None, frame_boot: int | None) -> str:
        if frame_connection not in {None, 0} and self._connection_generation not in {0, frame_connection}:
            return "OLD_CONNECTION"
        if frame_boot is not None and self._boot_id is not None and frame_boot != self._boot_id:
            return "BOOT_MISMATCH"
        return ""

    def _accept_identity(self, frame_connection: int | None, frame_boot: int | None) -> bool:
        with self._lock:
            reason = self._identity_reject_reason(frame_connection, frame_boot)
            if not reason:
                return True
            self._quarantine_locked(reason)
            return False

    def _quarantine_locked(self, reason: str) -> None:
        self._quarantined_reason = str(reason)
        self._revision += 1
        if self._latest is not None:
            self._latest = MatrixSnapshot(
                **{
                    **self._latest.__dict__,
                    "revision": self._revision,
                    "quarantinedReason": self._quarantined_reason,
                }
            )
