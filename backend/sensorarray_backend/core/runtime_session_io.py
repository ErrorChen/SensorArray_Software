from __future__ import annotations

import json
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


class RuntimeSessionIoMixin:
    def export_session_payload(self) -> dict[str, Any]:
        snap = snapshot_payload(self)
        history = self._history_export_frames()
        logs = self.rawLogs.snapshot(show_data=True, limit=self.rawLogs.maxLines)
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
            "rawLogs": logs["rows"],
            "events": list(self.deviceInfo.get("lifecycleEvents") or []),
            "parsedStatus": [],
            "diagnostics": snap["diagnostics"],
        }

    def export_session_file(self, fmt: str) -> tuple[bytes, str, str]:
        return export_session_bytes(self.export_session_payload(), fmt)

    def import_session_file(self, path: str) -> dict[str, Any]:
        frames = load_session_frames(path)
        if not frames:
            raise ValueError("session contains no measurement frames")
        # Import is an offline replay boundary, not a live command response.
        # Disconnect and reset every session-scoped state machine atomically so
        # a pending MACK/RAIL/ROWS transaction cannot leave the imported matrix
        # disagreeing with measurement.appliedMode.
        self.disconnect()
        import_session_generation = int(self.transport.status.get("sessionGeneration", 0) or 0)
        self.registry.reset_session()
        self.commands.reset_session(import_session_generation)
        self.telemetry.reset()
        self.matrixStore.reset_session()
        imported_frames = 0
        for frame in frames:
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
            if isinstance(parsed, MixedMeasurementFrame):
                configured = frame.configuredRowProfile or tuple(
                    mode if mode != "NONE" else "CAP" for mode in frame.row_mode_values()
                )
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
                configured = frame.configuredRowProfile or (mode,) * 8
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
        self.selectedMode = "replay"
        self.replayPath = str(Path(path))
        self._host_log("Replay", "info", f"Imported session data: {Path(path).name}")
        return {
            "ok": True,
            "path": str(Path(path)),
            "frames": imported_frames,
            "rows": frames[-1].rows,
            "measurementMode": frames[-1].mode,
        }

    def _history_export_frames(self) -> list[dict[str, Any]]:
        history = self.matrixStore.history
        frames: list[dict[str, Any]] = []
        for index in history.ordered_indices():
            values = np.asarray(history.values[index, :], dtype=np.float64)
            frames.append(
                {
                    "seq": int(history.seq[index]),
                    "timeSeconds": _json_number(history.timeSeconds[index]),
                    "deviceTimestampUs": _none_if_negative(history.deviceTimestampUs[index]),
                    "hostWallTime": _json_number(history.hostWallTimes[index]),
                    "hostReceivedUtc": (
                        datetime.fromtimestamp(float(history.hostWallTimes[index]), timezone.utc).isoformat()
                        if np.isfinite(history.hostWallTimes[index])
                        else ""
                    ),
                    "hostReceivedMonotonicNs": _none_if_negative(history.hostMonotonicNs[index]),
                    "rows": int(history.rows[index]),
                    "measurementMode": str(history.modes[index]),
                    "frameKind": str(history.modes[index]),
                    "unit": str(history.units[index]),
                    "scale": int(history.scales[index]),
                    "physicalValues": [_json_number(value) for value in values],
                    "valuesPf": [_json_number(value) for value in values] if history.modes[index] == "CAP" else [None] * 64,
                    "rawFixed": [_json_number(value) for value in history.rawFixed[index, :]],
                    "valid": [bool(value) for value in history.valid[index, :].tolist()],
                    "fresh": [bool(value) for value in history.fresh[index, :].tolist()],
                    "freshKnown": [bool(value) for value in history.freshKnown[index, :].tolist()],
                    "expected": [bool(value) for value in history.expected[index, :].tolist()],
                    "expectedKnown": [bool(value) for value in history.expectedKnown[index, :].tolist()],
                    "acquired": [bool(value) for value in history.acquired[index, :].tolist()],
                    "acquiredKnown": [bool(value) for value in history.acquiredKnown[index, :].tolist()],
                    "error": [bool(value) for value in history.error[index, :].tolist()],
                    "errorCodes": [None if int(value) < 0 else int(value) for value in history.errorCodes[index, :]],
                    "errorReasons": [str(value) for value in history.errorReasons[index, :]],
                    "pga": [None if int(value) < 0 else int(value) for value in history.pga[index, :]],
                    "pgaBypass": [bool(value) for value in history.pgaBypass[index, :].tolist()],
                    "generation": None if int(history.generations[index]) < 0 else int(history.generations[index]),
                    "requestId": None if int(history.requestIds[index]) < 0 else int(history.requestIds[index]),
                    "connectionGeneration": int(history.connectionGenerations[index]),
                    "bootId": _none_if_negative(history.bootIds[index]),
                    "rowsGeneration": _none_if_negative(history.rowsGenerations[index]),
                    "rowsRequestId": _none_if_negative(history.rowsRequestIds[index]),
                    "modeGeneration": _none_if_negative(history.modeGenerations[index]),
                    "modeRequestId": _none_if_negative(history.modeRequestIds[index]),
                    "profileGeneration": _none_if_negative(history.profileGenerations[index]),
                    "profileRequestId": _none_if_negative(history.profileRequestIds[index]),
                    "configuredRowProfile": [str(value) for value in history.rowModes[index, :]],
                    "wireRowProfile": str(history.wireProfiles[index] or "") or None,
                    "rowModes": [str(value) for value in history.rowModes[index, :]],
                    "rowUnits": [str(value) for value in history.rowUnits[index, :]],
                    "rowScales": [int(value) for value in history.rowScales[index, :]],
                    "rail": {
                        "railValid": bool(history.railValid[index]),
                        "railFresh": bool(history.railFresh[index]),
                        "railAge": _none_if_negative(history.railAge[index]),
                        "avddUv": _none_if_negative(history.avddUv[index]),
                        "avssUv": _none_if_signed_missing(history.avssUv[index]),
                        "railSpanUv": _none_if_negative(history.railSpanUv[index]),
                        "railSource": str(history.railSource[index]),
                        "railReason": str(history.railReason[index]),
                        "bootId": _none_if_negative(history.bootIds[index]),
                    },
                    "source": str(history.sources[index] or "history"),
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
