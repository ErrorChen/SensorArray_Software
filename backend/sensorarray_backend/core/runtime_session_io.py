from __future__ import annotations

import json
import itertools
from dataclasses import replace
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

from sensorarray_app.constants import APP_VERSION, CAP_FIXED_SCALE, CAP_INVALID_SENTINEL
from sensorarray_app.domain.models import (
    CapacitanceFrame,
    DisplayMode,
    MeasurementFrame,
    MixedMeasurementFrame,
    TransportEnvelope,
)
from sensorarray_backend.core.history import history_payload
from sensorarray_backend.core.session_data import (
    SessionFrame,
    export_session_bytes,
    frames_to_measurement_ascii_bytes,
    load_session_frames,
)
from sensorarray_backend.core.snapshot import snapshot_payload

from .runtime_display import _validate_offsets_matrix
from sensorarray_backend.core.session_data.recording_archive import is_recording_archive, iter_recording_archive, archive_events


class RuntimeSessionIoMixin:
    def export_session_payload(self) -> dict[str, Any]:
        snap = snapshot_payload(self)
        history = self._history_export_frames()
        session_id = self.recorder.sessionId or self._exportSessionId
        for frame in history:
            if not frame.get("sessionId"):
                frame["sessionId"] = session_id
        return {
            "metadata": {
                "appVersion": APP_VERSION,
                "schemaVersion": 3,
                "sessionId": session_id,
                "exportedAt": datetime.now(timezone.utc).isoformat(),
                "scope": "rolling_history",
                "historyFrameCount": len(history),
                "historyCapacity": self.matrixStore.history.capacity,
                "sourceTransport": snap["connection"]["mode"],
                "device": snap["connection"]["deviceLabel"],
                "frameSeq": snap["frame"]["seq"],
                "fps": snap["frame"]["fps"],
                "rows": snap["frame"]["rows"],
                "measurementMode": snap["measurement"]["appliedMode"],
                "quantity": snap["matrix"]["quantity"],
                "unit": snap["matrix"]["wireUnit"],
                "scale": snap["matrix"]["scale"],
            },
            "display": snap["display"],
            "offsetsPf": self.offsets_payload(),
            "currentMatrix": snap["matrix"],
            "selection": snap["selection"],
            "history": history_payload(self, latest_n=self.matrixStore.history.capacity),
            "historyFrames": history,
            "rawLogs": [],
            "events": [*list(self.deviceInfo.get("lifecycleEvents") or []), *list(self.displayOperationEvents)],
            "parsedStatus": [],
            "diagnostics": snap["diagnostics"],
        }

    def export_session_file(self, fmt: str) -> tuple[bytes, str, str]:
        return export_session_bytes(self.export_session_payload(), fmt)

    def _leave_imported_session(self) -> None:
        if self._importedSessionActive:
            with self._lock:
                self.matrixStore.clear()
                self.matrixStore.reset_session()
                self.displayOperationEvents.clear()
                self._importedSessionActive = False

    def import_session_file(self, path: str) -> dict[str, Any]:
        source = Path(path)
        frames = iter(iter_recording_archive(source) if is_recording_archive(source) else load_session_frames(path))
        first = next(frames, None)
        if first is None:
            raise ValueError("session contains no measurement frames")
        imported_events = archive_events(source)
        # Import is an offline replay boundary, not a live command response.
        # Disconnect and reset every session-scoped state machine atomically so
        # a pending MACK/RAIL/ROWS transaction cannot leave the imported matrix
        # disagreeing with measurement.appliedMode.
        self.disconnect()
        import_session_generation = int(self.transport.status.get("sessionGeneration", 0) or 0)
        self.registry.reset_session()
        self.commands.reset_session(import_session_generation)
        self.telemetry.reset()
        self.matrixStore.clear()
        self.matrixStore.reset_session()
        self.displayOperationEvents.clear()
        self._importedSessionActive = True
        imported_frames = 0
        for frame in itertools.chain((first,), frames):
            # Re-enter imported data through the exact current ASCII parser so
            # import and Replay exercise the same C/V/R, mask, Xhh, PGA and
            # CRC semantics as live transports.  The exported mode is an
            # authoritative offline-session boundary; it is not an optimistic
            # hardware mode transition.
            payload = frames_to_measurement_ascii_bytes([frame])
            envelope = TransportEnvelope(
                source="replay",
                channel="data",
                deviceId=str(Path(path)),
                sessionGeneration=import_session_generation,
                receivedMonotonicNs=time.monotonic_ns(),
                receivedWallTime=time.time(),
                rawPayload=payload,
            )
            parsed_frames = [
                event
                for event in self.registry.feed(envelope)
                if isinstance(event, (CapacitanceFrame, MeasurementFrame, MixedMeasurementFrame))
            ]
            if len(parsed_frames) != 1:
                raise ValueError(f"session frame {frame.seq} did not produce exactly one valid measurement frame")
            parsed = parsed_frames[0]
            # Parser timeouts use the current monotonic clock. Preserve the
            # original acquisition clocks only after validating the wire.
            parsed = replace(parsed, receivedMonotonicNs=frame.hostReceivedMonotonicNs if frame.hostReceivedMonotonicNs is not None else parsed.receivedMonotonicNs, receivedTime=frame.hostWallTime if frame.hostWallTime is not None else parsed.receivedTime)
            parsed_mode = (
                "MIXED"
                if isinstance(parsed, MixedMeasurementFrame)
                else ("CAP" if isinstance(parsed, CapacitanceFrame) else parsed.mode)
            )
            configured = frame.configuredRowProfile or (
                tuple(mode if mode != "NONE" else "CAP" for mode in frame.row_mode_values())
                if isinstance(parsed, MixedMeasurementFrame)
                else (parsed_mode,) * 8
            )
            if parsed.identity is not None and parsed.identity.session and int(parsed.identity.revision) > 0:
                from sensorarray_app.domain.config_identity import (
                    ConfigurationSnapshotEvent,
                    DomainTerminalStatus,
                    FirmwareConfigIdentity,
                )

                ident = parsed.identity
                authority = FirmwareConfigIdentity(
                    sessionId=ident.session,
                    bootId=ident.bootId,
                    revision=ident.revision,
                    appliedFrameBoundary=parsed.seq,
                    modeGeneration=ident.modeGeneration,
                    modeRequestId=ident.modeRequestId,
                    rowsGeneration=ident.rowsGeneration,
                    rowsRequestId=ident.rowsRequestId,
                    profileGeneration=ident.profileGeneration,
                    profileRequestId=ident.profileRequestId,
                    state="CAPACITANCE" if parsed_mode == "CAP" else ("VOLTAGE" if parsed_mode == "VOLT" else ("RESISTANCE" if parsed_mode == "RES" else "TRANSITION")),
                    mode=parsed_mode,
                    rows=parsed.rows,
                    profile=configured,
                )
                self.commands.apply_config_snapshot(
                    ConfigurationSnapshotEvent(
                        identity=authority,
                        stateError=0,
                        stateErrorHex="0x0",
                        modeTerminal=DomainTerminalStatus(0, "none", 0, "0x0"),
                        profileTerminal=DomainTerminalStatus(0, "none", 0, "0x0"),
                        rowsTerminal=DomainTerminalStatus(0, "none", 0, "0x0"),
                        sessionGeneration=import_session_generation,
                        source="replay",
                    )
                )
                self.matrixStore.install_authority(authority)
            elif isinstance(parsed, MixedMeasurementFrame):
                # Offline import is an authoritative replay boundary. It has
                # no live STATE? transaction, so install the identities
                # carried by the verified M/MR/K frame before admitting it.
                self.commands.resync_authoritative(
                    mode=self.commands.appliedMode,
                    rows=parsed.rows,
                    row_modes=configured,
                    profile_generation=parsed.profileGeneration,
                    profile_request_id=parsed.profileRequestId,
                )
                self.matrixStore.complete_resync(
                    mode=self.commands.appliedMode,
                    rows=parsed.rows,
                    row_modes=configured,
                    rows_generation=parsed.rowsGeneration,
                    rows_request_id=parsed.rowsRequestId,
                    rows_frame_seq=parsed.seq,
                    mode_generation=None,
                    mode_request_id=None,
                    profile_generation=parsed.profileGeneration,
                    profile_request_id=parsed.profileRequestId,
                )
            else:
                mode = "CAP" if isinstance(parsed, CapacitanceFrame) else parsed.mode
                mode_generation = None if isinstance(parsed, CapacitanceFrame) else parsed.generation
                mode_request_id = None if isinstance(parsed, CapacitanceFrame) else parsed.requestId
                rows_generation = parsed.generation if isinstance(parsed, CapacitanceFrame) else frame.rowsGeneration
                rows_request_id = parsed.requestId if isinstance(parsed, CapacitanceFrame) else frame.rowsRequestId
                self.commands.resync_authoritative(
                    mode=mode,
                    rows=parsed.rows,
                    row_modes=configured,
                    mode_generation=mode_generation,
                    mode_request_id=mode_request_id,
                    profile_generation=frame.profileGeneration,
                    profile_request_id=frame.profileRequestId,
                )
                self.matrixStore.complete_resync(
                    mode=mode,
                    rows=parsed.rows,
                    row_modes=configured,
                    rows_generation=rows_generation,
                    rows_request_id=rows_request_id,
                    rows_frame_seq=parsed.seq,
                    mode_generation=mode_generation,
                    mode_request_id=mode_request_id,
                    profile_generation=frame.profileGeneration,
                    profile_request_id=frame.profileRequestId,
                )
            self._handle_event(parsed)
            imported_frames += 1
        self.displayOperationEvents.clear()
        self.displayOperationEvents.extend(imported_events[-4096:])
        self.selectedMode = "replay"
        self.replayPath = str(Path(path))
        self._host_log("Replay", "info", f"Imported session data: {Path(path).name}")
        return {
            "ok": True,
            "path": str(Path(path)),
            "frames": imported_frames,
            "rows": frame.rows,
            "measurementMode": frame.mode,
            "operationEvents": len(imported_events),
        }

    def _history_export_frames(self) -> list[dict[str, Any]]:
        history = self.matrixStore.history
        frames: list[dict[str, Any]] = []
        for index in history.ordered_indices():
            frame_idx = int(index)
            mode = history.mode_for_frame(frame_idx)
            values = np.asarray(history.values[frame_idx, :], dtype=np.float64)
            frames.append(
                {
                    "seq": int(history.seq[frame_idx]),
                    "timeSeconds": _json_number(history.timeSeconds[frame_idx]),
                    "deviceTimestampUs": _none_if_negative(history.deviceTimestampUs[frame_idx]),
                    "hostWallTime": _json_number(history.hostWallTimes[frame_idx]),
                    "hostReceivedUtc": (
                        datetime.fromtimestamp(float(history.hostWallTimes[frame_idx]), timezone.utc).isoformat()
                        if np.isfinite(history.hostWallTimes[frame_idx])
                        else ""
                    ),
                    "hostReceivedMonotonicNs": _none_if_negative(history.hostMonotonicNs[frame_idx]),
                    "rows": int(history.rows[frame_idx]),
                    "measurementMode": mode,
                    "frameKind": mode,
                    "unit": history.unit_for_frame(frame_idx),
                    "scale": int(history.scales[frame_idx]),
                    "physicalValues": [_json_number(value) for value in values],
                    "valuesPf": [_json_number(value) for value in values] if mode == "CAP" else [None] * 64,
                    "rawFixed": [_json_number(value) for value in history.rawFixed[frame_idx, :]],
                    "valid": [bool(value) for value in history.valid[frame_idx, :].tolist()],
                    "fresh": [bool(value) for value in history.fresh[frame_idx, :].tolist()],
                    "freshKnown": [bool(value) for value in history.freshKnown[frame_idx, :].tolist()],
                    "expected": [bool(value) for value in history.expected[frame_idx, :].tolist()],
                    "expectedKnown": [bool(value) for value in history.expectedKnown[frame_idx, :].tolist()],
                    "acquired": [bool(value) for value in history.acquired[frame_idx, :].tolist()],
                    "acquiredKnown": [bool(value) for value in history.acquiredKnown[frame_idx, :].tolist()],
                    "error": [bool(value) for value in history.error[frame_idx, :].tolist()],
                    "errorCodes": [None if int(value) < 0 else int(value) for value in history.errorCodes[frame_idx, :]],
                    "errorReasons": history.error_reasons_for_frame(frame_idx),
                    "pga": [None if int(value) < 0 else int(value) for value in history.pga[frame_idx, :]],
                    "pgaBypass": [bool(value) for value in history.pgaBypass[frame_idx, :].tolist()],
                    "generation": None if int(history.generations[frame_idx]) < 0 else int(history.generations[frame_idx]),
                    "requestId": None if int(history.requestIds[frame_idx]) < 0 else int(history.requestIds[frame_idx]),
                    "connectionGeneration": int(history.connectionGenerations[frame_idx]),
                    "bootId": _none_if_negative(history.bootIds[frame_idx]),
                    "firmwareSession": history.firmware_session_for_frame(frame_idx),
                    "configRevision": _none_if_negative(history.configRevisions[frame_idx]),
                    "boundarySeq": _none_if_negative(history.boundarySeqs[frame_idx]),
                    "rowsGeneration": _none_if_negative(history.rowsGenerations[frame_idx]),
                    "rowsRequestId": _none_if_negative(history.rowsRequestIds[frame_idx]),
                    "modeGeneration": _none_if_negative(history.modeGenerations[frame_idx]),
                    "modeRequestId": _none_if_negative(history.modeRequestIds[frame_idx]),
                    "profileGeneration": _none_if_negative(history.profileGenerations[frame_idx]),
                    "profileRequestId": _none_if_negative(history.profileRequestIds[frame_idx]),
                    "configuredRowProfile": [str(value) for value in history.rowModes[frame_idx, :]],
                    "wireRowProfile": history.wire_profile_for_frame(frame_idx) or None,
                    "rowModes": [str(value) for value in history.rowModes[frame_idx, :]],
                    "rowUnits": [str(value) for value in history.rowUnits[frame_idx, :]],
                    "rowScales": [int(value) for value in history.rowScales[frame_idx, :]],
                    "rail": {
                        "railValid": bool(history.railValid[frame_idx]),
                        "railFresh": bool(history.railFresh[frame_idx]),
                        "railAge": _none_if_negative(history.railAge[frame_idx]),
                        "avddUv": _none_if_negative(history.avddUv[frame_idx]),
                        "avssUv": _none_if_signed_missing(history.avssUv[frame_idx]),
                        "railSpanUv": _none_if_negative(history.railSpanUv[frame_idx]),
                        "railSource": history.rail_source_for_frame(frame_idx),
                        "railReason": history.rail_reason_for_frame(frame_idx),
                        "bootId": _none_if_negative(history.railBootIds[frame_idx]),
                    },
                    "source": history.source_for_frame(frame_idx) or "history",
                }
            )
        return frames

    def _session_frame_to_capacitance(self, frame: SessionFrame):
        rows = max(1, min(8, int(frame.rows)))
        cells = rows * 8
        values = np.asarray(frame.valuesPf, dtype=np.float64).reshape(64)
        valid = np.asarray(frame.valid, dtype=bool).reshape(64) & np.isfinite(values)
        corrected = values[:cells].copy()
        corrected[~valid[:cells]] = np.nan
        raw_pf = corrected + float(self.ui.circuitOffsetPf)
        raw_fixed = np.full(cells, CAP_INVALID_SENTINEL, dtype=np.int64)
        raw_fixed[valid[:cells]] = np.rint(raw_pf[valid[:cells]] * CAP_FIXED_SCALE).astype(np.int64)
        return CapacitanceFrame(
            seq=int(frame.seq),
            timestampUs=int(float(frame.timeSeconds) * 1_000_000),
            rows=rows,
            cells=cells,
            generation=1,
            requestId=1,
            rowFreshMask=(1 << rows) - 1,
            primaryFreshMask=(1 << rows) - 1,
            secondaryFreshMask=(1 << rows) - 1,
            badStaleCount=0,
            badMixedCount=0,
            badInvalidCount=int((~valid[:cells]).sum()),
            rawFixedValues=raw_fixed,
            rawPfValues=raw_pf,
            correctedPfValues=corrected,
            validMask=valid[:cells],
            sourceTransport="import",
            sessionGeneration=0,
            receivedTime=time.time(),
            receivedMonotonicNs=time.monotonic_ns(),
        )

    def _restore_exported_session_settings(self, replay_path: Path) -> bool:
        if replay_path.suffix.lower() != ".json":
            return False
        try:
            payload = json.loads(replay_path.read_text(encoding="utf-8"))
        except Exception:
            return False
        if not isinstance(payload, dict) or "metadata" not in payload or "currentMatrix" not in payload:
            return False
        offsets = payload.get("offsetsPf")
        if isinstance(offsets, list):
            self.ui.userOffsetsPf = [[float(value) for value in row] for row in _validate_offsets_matrix(offsets).tolist()]
        display = payload.get("display")
        if isinstance(display, dict):
            mode = display.get("displayMode")
            self.ui.displayMode = DisplayMode.ABSOLUTE_C if mode == DisplayMode.DELTA_PERCENT.value else DisplayMode(str(mode or DisplayMode.ABSOLUTE_C.value))
            self.ui.pendingDisplayMode = None
        return True


def _json_number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not np.isfinite(number):
        return None
    return number


def _none_if_negative(value: Any) -> int | None:
    parsed = int(value)
    return None if parsed < 0 else parsed


def _none_if_signed_missing(value: Any) -> int | None:
    parsed = int(value)
    return None if parsed == np.iinfo(np.int64).min else parsed
