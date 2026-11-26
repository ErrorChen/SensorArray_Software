from __future__ import annotations

from typing import Any

from sensorarray_app.domain.config_identity import FirmwareConfigIdentity, FrameIdentity, u32_compare
from sensorarray_app.domain.models import MeasurementFrame
from sensorarray_app.store.matrix_snapshot import (
    MatrixSnapshot,
    _normalize_mode,
    _normalize_row_modes,
)


class MatrixGateMixin:
    """Authoritative v2 CONFIG / v1 generation, sequence, geometry & boot gate."""

    def install_authority(self, authority: FirmwareConfigIdentity, *, owner_token: str = "") -> int:
        """Atomically install one firmware CONFIG authority snapshot for frame gating."""

        if not authority.sessionId or authority.revision == 0:
            with self._lock:
                self._resync_required = True
                self._quarantine_locked("WAITING_FOR_DEVICE_RESYNC")
                return self._authority_version

        with self._lock:
            previous = self._authority
            rows = int(authority.rows)
            expected_token = owner_token or self._owner_token
            latest_matches_authority = (
                self._latest is not None
                and self._latest.firmwareSession == authority.sessionId
                and self._latest.bootId == authority.bootId
                and self._latest.configRevision == authority.revision
                and self._latest.activeRows == rows
                and (not expected_token or not self._latest.ownerToken or self._latest.ownerToken == expected_token)
                and (
                    authority.appliedFrameBoundary is None
                    or (
                        self._latest.seq is not None
                        and (seq_cmp := u32_compare(self._latest.seq, authority.appliedFrameBoundary)) is not None
                        and seq_cmp >= 0
                    )
                )
                and (
                    self._latest.mode == "MIXED"
                    if authority.mode == "MIXED"
                    else self._latest.mode == authority.mode
                )
                and tuple(self._latest.rowModes[:rows]) == tuple(authority.profile[:rows])
            )
            visual_changed = (
                (
                    previous is not None
                    and (
                        previous.sessionId != authority.sessionId
                        or previous.bootId != authority.bootId
                        or previous.mode != authority.mode
                        or previous.rows != rows
                        or previous.profile[:rows] != authority.profile[:rows]
                    )
                )
                or (previous is None and not latest_matches_authority)
            )
            self._authority = authority
            self._authority_version += 1
            if owner_token:
                self._owner_token = str(owner_token)
            self._active_rows = rows
            self._geometry_known = True
            self._row_modes = authority.profile
            self._applied_mode = authority.profile[0] if authority.mode == "MIXED" else (
                authority.mode if authority.mode in {"CAP", "VOLT", "RES"} else self._applied_mode
            )
            self._rows_generation = authority.rowsGeneration
            self._rows_request_id = authority.rowsRequestId
            self._rows_frame_seq = authority.appliedFrameBoundary
            self._gate_generation = authority.modeGeneration
            self._gate_request_id = authority.modeRequestId
            self._gate_frame_seq = authority.appliedFrameBoundary
            self._profile_generation = authority.profileGeneration
            self._profile_request_id = authority.profileRequestId
            self._profile_frame_seq = authority.appliedFrameBoundary
            if authority.bootId is not None:
                self._boot_id = int(authority.bootId)
            inactive_device_reason = (
                "DEVICE_FAULT"
                if authority.state in {"DEGRADED", "FAULT"}
                else (
                    "DEVICE_SAFE_NO_ACTIVE_MODE"
                    if authority.mode == "NONE" or authority.state in {"SAFE", "UNINITIALISED"}
                    else ""
                )
            )
            self._resync_required = False
            self._revision += 1
            if inactive_device_reason:
                self._latest = None
                self._quarantined_reason = inactive_device_reason
            elif visual_changed:
                self._latest = None
                self._quarantined_reason = "WAITING_FOR_AUTHORITATIVE_FRAME"
            elif self._latest is not None:
                self._latest = MatrixSnapshot(
                    **{
                        **self._latest.__dict__,
                        "revision": self._revision,
                        "firmwareSession": authority.sessionId,
                        "configRevision": authority.revision,
                        "boundarySeq": authority.appliedFrameBoundary,
                        "quarantinedReason": "",
                    }
                )
            return self._authority_version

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
            self._profile_generation = None
            self._profile_request_id = request_id
            self._profile_frame_seq = frame_seq
            if self._authority is not None and changed:
                self._authority = None
                self._authority_version += 1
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
            if self._authority is not None and changed:
                self._authority = None
                self._authority_version += 1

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
            if self._authority is not None and changed:
                self._authority = None
                self._authority_version += 1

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
            self._authority = None
            self._authority_version += 1
            self._owner_token = ""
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

    def begin_connection(self, connection_generation: int, *, owner_token: str = "") -> None:
        """Start a physical link epoch while preserving experiment history."""

        with self._lock:
            self._connection_generation = int(connection_generation)
            if owner_token:
                self._owner_token = str(owner_token)
            self._authority = None
            self._authority_version += 1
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
        """Atomically install a complete legacy STATE/ROWS/ROWMODES snapshot."""

        normalized_mode = _normalize_mode(mode)
        normalized_profile = _normalize_row_modes(row_modes)
        active_rows = int(rows)
        if not 1 <= active_rows <= 8:
            raise ValueError("rows must be 1..8")
        with self._lock:
            changed = (
                normalized_mode != self._applied_mode
                or active_rows != self._active_rows
                or normalized_profile != self._row_modes
            )
            self._authority = None
            self._authority_version += 1
            self._applied_mode = normalized_mode
            self._gate_generation = mode_generation
            self._gate_request_id = mode_request_id
            self._gate_frame_seq = None
            self._active_rows = active_rows
            self._geometry_known = True
            self._rows_generation = rows_generation
            self._rows_request_id = rows_request_id
            self._rows_frame_seq = rows_frame_seq
            self._row_modes = normalized_profile
            self._profile_generation = profile_generation
            self._profile_request_id = profile_request_id
            self._profile_frame_seq = None
            homogeneous = normalized_profile[0] if len(set(normalized_profile)) == 1 else None
            if homogeneous is not None:
                self._applied_mode = homogeneous
            self._resync_required = False
            self._revision += 1
            if changed:
                self._latest = None
            self._quarantined_reason = "WAITING_FOR_AUTHORITATIVE_FRAME"

    def observe_device_reboot(self, new_boot_id: int) -> None:
        """Clear boot-scoped gates while retaining experiment history."""

        with self._lock:
            self._revision += 1
            self._authority = None
            self._authority_version += 1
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

    def _accept_v2_locked(
        self,
        *,
        expected_config_mode: str,
        rows: int,
        seq: int,
        identity: FrameIdentity | None,
        active_profile: tuple[str, ...] | None = None,
    ) -> str:
        """Return empty string if accepted, or a machine-readable rejection reason."""

        auth = self._authority
        assert auth is not None and auth.known
        if self._resync_required:
            self._quarantine_locked("WAITING_FOR_DEVICE_RESYNC")
            return "waiting_for_device_resync"
        if identity is None:
            self.rejectedStaleGeneration += 1
            self._quarantine_locked("IDENTITY_MISSING")
            return "identity_missing"
        if identity.session != auth.sessionId:
            self.rejectedStaleGeneration += 1
            self._quarantine_locked("SESSION_MISMATCH")
            return "session_mismatch"
        rev_cmp = u32_compare(identity.revision, auth.revision)
        if rev_cmp is None or rev_cmp < 0:
            self.rejectedStaleGeneration += 1
            self._quarantine_locked("GENERATION_MISMATCH")
            return "stale_revision"
        if rev_cmp > 0:
            self._quarantine_locked("AHEAD_OF_AUTHORITY")
            return "ahead_of_authority"
        if auth.appliedFrameBoundary is not None:
            seq_cmp = u32_compare(seq, auth.appliedFrameBoundary)
            if seq_cmp is None or seq_cmp < 0:
                self.rejectedBeforeBoundary += 1
                self._quarantine_locked("GENERATION_MISMATCH")
                return "pre_boundary_frame"
        if auth.mode == "NONE" or expected_config_mode != auth.mode:
            self.rejectedWrongMode += 1
            self._quarantine_locked("STALE_PROFILE")
            return "mode_mismatch"
        if int(rows) != int(auth.rows):
            self.rejectedWrongMode += 1
            self._quarantine_locked("STALE_PROFILE")
            return "rows_mismatch"
        if (identity.modeGeneration, identity.modeRequestId) != (auth.modeGeneration, auth.modeRequestId):
            self.rejectedStaleGeneration += 1
            self._quarantine_locked("GENERATION_MISMATCH")
            return "mode_identity_mismatch"
        if (identity.rowsGeneration, identity.rowsRequestId) != (auth.rowsGeneration, auth.rowsRequestId):
            self.rejectedStaleGeneration += 1
            self._quarantine_locked("GENERATION_MISMATCH")
            return "rows_identity_mismatch"
        if (identity.profileGeneration, identity.profileRequestId) != (auth.profileGeneration, auth.profileRequestId):
            self.rejectedStaleGeneration += 1
            self._quarantine_locked("GENERATION_MISMATCH")
            return "profile_identity_mismatch"
        if expected_config_mode == "MIXED":
            if active_profile is None or tuple(active_profile[:rows]) != tuple(auth.profile[:rows]):
                self.rejectedWrongMode += 1
                self._quarantine_locked("STALE_PROFILE")
                return "profile_mismatch"
        return ""

    def _accept_locked(
        self,
        mode: str,
        rows: int,
        seq: int,
        generation: int | None,
        request_id: int | None,
        *,
        modern: bool,
    ) -> bool:
        if self._resync_required:
            self._quarantine_locked("WAITING_FOR_DEVICE_RESYNC")
            return False
        normalized = _normalize_mode(mode)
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

    def _accept_mixed_locked(
        self,
        seq: int,
        rows: int,
        rows_generation: int,
        rows_request_id: int,
        profile: tuple[str, ...],
        generation: int,
        request_id: int,
    ) -> bool:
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

    def _identity_reject_reason(self, frame_connection: int | None, frame_boot: int | None, frame_owner: str = "") -> str:
        if self._owner_token and frame_owner and frame_owner != self._owner_token:
            return "OLD_OWNER"
        if frame_connection not in {None, 0} and self._connection_generation not in {0, frame_connection}:
            return "OLD_CONNECTION"
        if frame_boot is not None and self._boot_id is not None and frame_boot != self._boot_id:
            return "BOOT_MISMATCH"
        return ""

    def _accept_identity_locked(
        self,
        frame_connection: int | None,
        frame_boot: int | None,
        frame_owner: str = "",
    ) -> bool:
        reason = self._identity_reject_reason(frame_connection, frame_boot, frame_owner)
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
