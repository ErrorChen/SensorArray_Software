from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any

import numpy as np

from sensorarray_app.domain.baseline import BaselineSession
from sensorarray_app.domain.config_identity import FirmwareConfigIdentity
from sensorarray_app.domain.models import (
    CapacitanceFrame,
    DisplayMode,
    MeasurementFrame,
    MixedMeasurementFrame,
    RailTelemetry,
)

MAX_STAGED_FRAMES = 16
STAGED_FRAME_TTL_S = 2.0


def _baseline_invalid_reason(reasons: list[str]) -> str:
    counts: dict[str, int] = {}
    for reason in reasons:
        counts[reason] = counts.get(reason, 0) + 1
    counts.pop("inactive", None)
    counts.pop("valid", None)
    if not counts:
        return "no valid baseline cells"
    reason, count = max(counts.items(), key=lambda item: item[1])
    return f"{reason} ({count} cells)"


class RuntimeBaselineAndFramesMixin:
    """Handles frame gating, bounded ahead-of-authority staging, and baseline sessions."""

    def record_display_operation(self, kind: str, **detail: object) -> None:
        """Journal display transforms separately from immutable scientific frames."""
        with self._lock:
            snap = self.matrixStore.snapshot()
            baseline = self.ui.baseline
            baseline_state = None
            if baseline is not None:
                values = np.asarray(baseline.valuesPf).reshape(64)
                valid = np.asarray(baseline.validMask).reshape(64)
                baseline_state = {
                    "valuesPf": [float(v) if np.isfinite(v) else None for v in values],
                    "validMask": valid.tolist(),
                    "startMonotonicNs": baseline.startMonotonicNs,
                    "endMonotonicNs": baseline.endMonotonicNs,
                }
            event = {
                "kind": kind,
                "hostTimestampUtc": datetime.now(timezone.utc).isoformat(),
                "hostMonotonicNs": time.monotonic_ns(),
                "afterFrameSeq": snap.seq,
                "connectionGeneration": snap.connectionGeneration,
                "bootId": snap.bootId if snap.bootId is not None else self.commands.bootId,
                "firmwareSession": snap.firmwareSession,
                "configRevision": snap.configRevision,
                "deviceTimestampUs": snap.timestampUs,
                "boundarySeq": snap.boundarySeq,
                "offsetsPf": self.user_offsets_array().reshape(8, 8).tolist(),
                "circuitOffsetPf": float(self.ui.circuitOffsetPf),
                "displayMode": self.ui.displayMode.value,
                "voltageReference": self.ui.voltageReference,
                "baseline": baseline_state,
                **detail,
            }
            self.displayOperationEvents.append(event)
            self.recorder.record_event(kind, event)

    def capture_baseline(self) -> None:
        snap = self.matrixStore.snapshot()
        has_cap_rows = any(mode == "CAP" for mode in snap.rowModes[: snap.activeRows])
        baseline_generation = snap.profileGeneration if snap.layout == "MIXED" else snap.firmwareGeneration
        baseline_request_id = snap.profileRequestId if snap.layout == "MIXED" else snap.requestId
        if not has_cap_rows or snap.seq is None or baseline_generation is None or baseline_request_id is None:
            self._baseline_session = None
            self.ui.pendingDisplayMode = None
            self.ui.baseline = None
            self.ui.displayMode = DisplayMode.ABSOLUTE_C
            self.ui.baselineStatus = "No data"
            self.ui.baselineInvalidReason = "Available when an active row uses CAP" if not has_cap_rows else "No capacitance frame yet"
            return
        if self.ui.displayMode == DisplayMode.DELTA_PERCENT:
            self.ui.pendingDisplayMode = DisplayMode.DELTA_PERCENT
            self.ui.displayMode = DisplayMode.ABSOLUTE_C
        self.ui.baseline = None
        self._baseline_session = BaselineSession(
            sessionGeneration=snap.sessionGeneration,
            transport=self.transport.status.get("transport", "none"),
            # The displayed USB path/BLE address is not the producer stable ID.
            # Bind to the already accepted frame epoch instead.
            deviceId="" if snap.ownerToken else self.transport.status.get("device", ""),
            ownerToken=snap.ownerToken,
            connectionGeneration=snap.connectionGeneration,
            bootId=snap.bootId,
            firmwareSession=snap.firmwareSession,
            configRevision=snap.configRevision,
            activeRows=snap.activeRows,
            firmwareGeneration=baseline_generation,
            requestId=baseline_request_id,
            measurementDomain="capacitance",
            circuitOffsetPf=self.registry.cap.circuit_offset_pf,
            startMonotonicNs=time.monotonic_ns(),
            userOffsetsPf=self.user_offsets_array().reshape(64),
        )
        self.ui.baselineStatus = "Capturing baseline..."
        self.ui.baselineInvalidReason = ""

    def reset_baseline(self) -> None:
        with self._lock:
            self._baseline_session = None
            self.ui.baseline = None
            self.ui.displayMode = DisplayMode.ABSOLUTE_C
            self.ui.pendingDisplayMode = None
            self.ui.baselineStatus = "Reset"
            self.ui.baselineInvalidReason = ""

    def cancel_baseline(self) -> None:
        if self._baseline_session is not None:
            self._baseline_session.cancelled = True
        self._baseline_session = None
        self.ui.baselineStatus = "Cancelled"

    def invalidate_baseline(self, reason: str) -> None:
        with self._lock:
            self._baseline_session = None
            self.ui.baseline = None
            self.ui.displayMode = DisplayMode.ABSOLUTE_C
            self.ui.pendingDisplayMode = None
            self.ui.baselineStatus = "Invalid"
            self.ui.baselineInvalidReason = reason
            self.record_display_operation("BASELINE_INVALIDATED", reason=reason)

    def _handle_capacitance_frame(self, event: CapacitanceFrame) -> None:
        if self.matrixStore.add_capacitance(event):
            self._consecutiveGateRejects = 0
            self._record_frame_stats(event)
            self._record_scientific_frame(event)
            if self._baseline_session is not None:
                self._baseline_session.add_frame(event)
            return
        self._handle_rejected_scientific_frame(event, "CAP", event.seq, event.generation, event.requestId)

    def _handle_modern_measurement_frame(self, event: MeasurementFrame) -> None:
        first_session_measurement = self.matrixStore.snapshot().seq is None
        if (
            self.commands.currentAuthority is None
            and event.identity is None
            and self.commands.pendingMode is None
            and self.commands.pendingRowModes is None
            and self.commands.transitionState == "applied"
            and self.commands.rowModeTransitionState == "applied"
            and self.commands.modeRequestId is None
            and self.commands.rowModeRequestId is None
            and not self.commands.modeError
            and not self.commands.rowModeError
            and self.commands.appliedMode != event.mode
            and self.commands.modeGeneration is None
            and self.commands.rowModeGeneration is None
            and first_session_measurement
        ):
            changed = self.commands.observe_mode_frame(event.mode, event.generation, event.requestId, event.seq)
            if changed:
                self.matrixStore.sync_measurement_mode_from_frame(event)
                self.invalidate_baseline("measurement mode changed")
                self._measurement_mode_visual_reset()
        if self.matrixStore.add_measurement(event):
            self._consecutiveGateRejects = 0
            self._record_frame_stats(event)
            rail_span_uv = (
                int(event.avddUv) - int(event.avssUv)
                if event.avddUv is not None and event.avssUv is not None
                else None
            )
            existing_rail = self.telemetry.railTelemetry
            same_boot_rail = existing_rail is not None and (
                existing_rail.bootId is None
                or event.bootId is None
                or existing_rail.bootId == event.bootId
            )
            if self.commands.railConfigured or (same_boot_rail and existing_rail.source == "external"):
                rail_source = "external"
            elif same_boot_rail and existing_rail.source:
                rail_source = existing_rail.source
            else:
                rail_source = "internal_monitor"
            self.telemetry.update_rail(
                RailTelemetry(
                    railSpanUv=rail_span_uv,
                    valid=bool(event.railValid),
                    fresh=bool(event.railValid),
                    age=int(event.railAgeFrames),
                    ageMs=None,
                    source=rail_source,
                    reason="ok" if event.railValid else "rail_invalid",
                    timestamp=float(event.receivedTime),
                    rawFields=dict(event.rawFields),
                    avddUv=int(event.avddUv),
                    avssUv=int(event.avssUv),
                    bootId=event.bootId,
                    firmwareSession=event.identity.session if event.identity else "",
                    ownerToken=event.ownerToken,
                )
            )
            self._record_scientific_frame(event)
            return
        self._handle_rejected_scientific_frame(event, event.mode, event.seq, event.generation, event.requestId)

    def _handle_mixed_frame(self, event: MixedMeasurementFrame) -> None:
        configured_profile = list(self.commands.appliedRowModes)
        configured_profile[: event.rows] = list(event.activeProfile)
        configured_profile_tuple = tuple(configured_profile)
        first_session_measurement = self.matrixStore.snapshot().seq is None
        if (
            self.commands.currentAuthority is None
            and event.identity is None
            and self.commands.pendingRowModes is None
            and self.commands.pendingMode is None
            and self.commands.rowModeTransitionState == "applied"
            and self.commands.transitionState == "applied"
            and self.commands.rowModeRequestId is None
            and self.commands.modeRequestId is None
            and not self.commands.rowModeError
            and not self.commands.modeError
            and self.commands.rowModeGeneration is None
            and self.commands.modeGeneration is None
            and first_session_measurement
        ):
            changed = self.commands.observe_row_modes_frame(
                configured_profile_tuple,
                event.profileGeneration,
                event.profileRequestId,
                event.seq,
            )
            if changed:
                self.matrixStore.apply_row_modes(
                    configured_profile_tuple,
                    event.profileGeneration,
                    event.profileRequestId,
                    event.seq,
                )
        rail = self.telemetry.railTelemetry
        if self.matrixStore.add_mixed(event, rail=rail):
            self._consecutiveGateRejects = 0
            self._record_frame_stats(event)
            self._record_scientific_frame(event)
            if self._baseline_session is not None:
                self._add_mixed_baseline_frame(event)
            return
        self._handle_rejected_scientific_frame(event, "MIXED", event.seq, event.profileGeneration, event.profileRequestId)

    def _handle_rejected_scientific_frame(
        self,
        event: CapacitanceFrame | MeasurementFrame | MixedMeasurementFrame,
        mode: str,
        seq: int,
        generation: int | None,
        request_id: int | None,
    ) -> None:
        reason = getattr(self.matrixStore, "lastGateReason", "")
        if reason == "ahead_of_authority" and event.identity is not None:
            self._stage_early_frame(event)
            self.synchronizer.request_resync("ahead_of_authority")
        elif reason not in {"", "identity_mismatch"}:
            self._consecutiveGateRejects += 1
            if self._consecutiveGateRejects >= 3:
                self.synchronizer.request_resync("sustained_gate_reject")
        self._frame_drop_log(mode, seq, generation, request_id, reason=reason)

    def _stage_early_frame(self, event: CapacitanceFrame | MeasurementFrame | MixedMeasurementFrame) -> None:
        now_mono = time.monotonic()
        self._expire_staged_frames(now_mono)
        if len(self._stagedFrames) >= MAX_STAGED_FRAMES:
            self._stagedFrames.pop(0)
        self._stagedFrames.append((now_mono, event))

    def _expire_staged_frames(self, now_mono: float | None = None) -> None:
        if not self._stagedFrames:
            return
        cutoff = (time.monotonic() if now_mono is None else float(now_mono)) - STAGED_FRAME_TTL_S
        self._stagedFrames = [(ts, frame) for ts, frame in self._stagedFrames if ts >= cutoff]

    def _drain_staged_frames(self, authority: FirmwareConfigIdentity) -> None:
        if not self._stagedFrames:
            return
        self._expire_staged_frames()
        remaining: list[tuple[float, Any]] = []
        matched: list[Any] = []
        for ts, frame in self._stagedFrames:
            identity = getattr(frame, "identity", None)
            if identity is not None and identity.session == authority.sessionId and identity.revision == authority.revision:
                matched.append(frame)
            elif identity is not None and identity.session == authority.sessionId and identity.revision > authority.revision:
                remaining.append((ts, frame))
        self._stagedFrames = remaining
        for frame in sorted(matched, key=lambda item: int(item.seq)):
            if isinstance(frame, CapacitanceFrame):
                self._handle_capacitance_frame(frame)
            elif isinstance(frame, MeasurementFrame):
                self._handle_modern_measurement_frame(frame)
            elif isinstance(frame, MixedMeasurementFrame):
                self._handle_mixed_frame(frame)

    def _establish_replay_frame_boundary(
        self,
        event: CapacitanceFrame | MeasurementFrame | MixedMeasurementFrame,
    ) -> None:
        """Admit a verified offline frame after a replay transport reset."""

        if isinstance(event, MixedMeasurementFrame):
            configured = list(self.commands.appliedRowModes)
            configured[: event.rows] = list(event.activeProfile)
            row_modes = tuple(configured)
            mode = self.commands.appliedMode
            rows_generation = event.rowsGeneration
            rows_request_id = event.rowsRequestId
            rows_frame_seq = event.seq
            mode_generation = None
            mode_request_id = None
            profile_generation = event.profileGeneration
            profile_request_id = event.profileRequestId
        else:
            mode = "CAP" if isinstance(event, CapacitanceFrame) else event.mode
            row_modes = (mode,) * 8
            rows_generation = event.generation if isinstance(event, CapacitanceFrame) else None
            rows_request_id = event.requestId if isinstance(event, CapacitanceFrame) else None
            rows_frame_seq = event.seq if isinstance(event, CapacitanceFrame) else None
            mode_generation = None if isinstance(event, CapacitanceFrame) else event.generation
            mode_request_id = None if isinstance(event, CapacitanceFrame) else event.requestId
            profile_generation = None
            profile_request_id = None

        self.commands.resync_authoritative(
            mode=mode,
            rows=event.rows,
            row_modes=row_modes,
            mode_generation=mode_generation,
            mode_request_id=mode_request_id,
            profile_generation=profile_generation,
            profile_request_id=profile_request_id,
        )
        self.matrixStore.complete_resync(
            mode=mode,
            rows=event.rows,
            row_modes=row_modes,
            rows_generation=rows_generation,
            rows_request_id=rows_request_id,
            rows_frame_seq=rows_frame_seq,
            mode_generation=mode_generation,
            mode_request_id=mode_request_id,
            profile_generation=profile_generation,
            profile_request_id=profile_request_id,
        )

    def _record_scientific_frame(
        self,
        frame: CapacitanceFrame | MeasurementFrame | MixedMeasurementFrame,
    ) -> None:
        accepted = self.recorder.record_frame(
            frame,
            configured_row_profile=self.commands.appliedRowModes,
            rail=self.telemetry.rail_snapshot(time.time()),
        )
        if self.recorder.state == "RECORDING" and not accepted:
            self.stats.record_reject("recorder_queue_drop")

    def _record_frame_stats(
        self,
        frame: CapacitanceFrame | MeasurementFrame | MixedMeasurementFrame,
    ) -> None:
        usb = self.deviceInfo.get("usbStream") or {}
        self.stats.record_frame(
            seq=frame.seq,
            source=frame.sourceTransport,
            boot_id=frame.bootId,
            connection_generation=frame.connectionGeneration,
            usb_mode=usb.get("mode"),
            data_every=usb.get("dataEvery"),
        )

    def _add_mixed_baseline_frame(self, frame: MixedMeasurementFrame) -> bool:
        """Capture only CAP cells from one mixed frame with per-cell freshness."""

        session = self._baseline_session
        if session is None or session.cancelled:
            return False
        if frame.receivedMonotonicNs < session.startMonotonicNs or frame.receivedMonotonicNs >= session.endMonotonicNs:
            return False
        matches = (
            session.matches_epoch(frame)
            and frame.profileGeneration == session.firmwareGeneration
            and frame.profileRequestId == session.requestId
        )
        if not matches:
            session.rejectedFrameCount += 1
            return False
        session.frameCount += 1
        offsets = (
            np.asarray(session.userOffsetsPf, dtype=np.float64).reshape(64)
            if session.userOffsetsPf is not None
            else np.zeros(64, dtype=np.float64)
        )
        for row_frame in frame.rowFrames:
            if row_frame.mode != "CAP":
                continue
            row_index = int(row_frame.row) - 1
            values = np.asarray(row_frame.physicalValues, dtype=np.float64).reshape(8)
            valid = np.asarray(row_frame.validMask, dtype=bool).reshape(8)
            fresh = np.asarray(row_frame.freshMask, dtype=bool).reshape(8)
            for col_index in range(8):
                cell_index = row_index * 8 + col_index
                value = float(values[col_index] - offsets[cell_index])
                if valid[col_index] and fresh[col_index] and np.isfinite(value):
                    session._samples[cell_index].append(value)
        return True

    def _frame_drop_log(
        self,
        mode: str,
        seq: int,
        generation: int | None,
        request_id: int | None,
        *,
        reason: str = "",
    ) -> None:
        detail = f",reason={reason}" if reason else ""
        self._host_log(
            "FRAME_DROP",
            "warning",
            f"Dropped stale/wrong-mode frame mode={mode},seq={seq},gen={generation},rid={request_id}{detail}",
        )

    def _complete_baseline_if_due(self) -> None:
        session = self._baseline_session
        if session is None:
            return
        now_ns = time.monotonic_ns()
        if now_ns < session.endMonotonicNs and not session.cancelled:
            return
        result = session.complete()
        valid_count = int(result.validMask.sum())
        if valid_count:
            self.ui.baseline = result
            self.ui.baselineStatus = "Ready"
            self.ui.baselineInvalidReason = ""
            if self.ui.pendingDisplayMode == DisplayMode.DELTA_PERCENT:
                self.ui.displayMode = DisplayMode.DELTA_PERCENT
        else:
            self.ui.baseline = None
            self.ui.displayMode = DisplayMode.ABSOLUTE_C
            reason = _baseline_invalid_reason(result.invalidReasons)
            self.ui.baselineStatus = "Invalid"
            self.ui.baselineInvalidReason = reason
        self.ui.pendingDisplayMode = None
        self._baseline_session = None
        self.record_display_operation("BASELINE_COMPLETE", validCells=valid_count, frameCount=result.frameCount, rejectedFrameCount=result.rejectedFrameCount, invalidReason=self.ui.baselineInvalidReason)

    def baseline_status_code(self) -> str:
        if self._baseline_session is not None:
            return "capturing"
        if self.ui.baseline is not None:
            return "ready"
        if self.ui.baselineStatus.lower().startswith("no data"):
            return "no_data"
        if self.ui.baselineStatus.lower().startswith("reset"):
            return "reset"
        if self.ui.baselineStatus.lower().startswith("invalid"):
            return "invalid"
        return "idle"
