from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import gzip
import math
import queue
import threading
from pathlib import Path
import time
from typing import Any
import uuid

import numpy as np

from sensorarray_app.domain.models import CapacitanceFrame, MeasurementFrame, MixedMeasurementFrame


SESSION_SCHEMA_VERSION = 3


class RawRecordingWriter:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.queue: queue.Queue[bytes | None] = queue.Queue(maxsize=4096)
        self._closed = threading.Event()
        self._thread = threading.Thread(target=self._run, name="SensorArrayRawRecorder", daemon=True)
        self._thread.start()

    def write(self, payload: bytes) -> None:
        if self._closed.is_set():
            return
        try:
            self.queue.put_nowait(bytes(payload))
        except queue.Full:
            pass

    def close(self) -> None:
        self._closed.set()
        try:
            self.queue.put(None, timeout=0.5)
        except queue.Full:
            # Make room for sentinel if queue is saturated so close never deadlocks.
            try:
                self.queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self.queue.put_nowait(None)
            except queue.Full:
                pass
        self._thread.join(timeout=2.0)

    def _run(self) -> None:
        handle = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            handle = self.path.open("ab")
            while True:
                item = self.queue.get()
                try:
                    if item is None:
                        handle.flush()
                        return
                    handle.write(item)
                finally:
                    self.queue.task_done()
        except Exception:
            return
        finally:
            if handle is not None:
                try:
                    handle.close()
                except Exception:
                    pass


@dataclass
class _RecordingContext:
    sessionId: str
    directory: Path
    queue: queue.Queue[tuple[str, dict[str, Any]] | None]
    startedAt: str
    eventQueue: queue.Queue[tuple[str, dict[str, Any]] | None] = field(default_factory=lambda: queue.Queue(maxsize=1024))
    customMetadata: dict[str, Any] = field(default_factory=dict)
    receivedFrames: int = 0
    writtenFrames: int = 0
    writtenEvents: int = 0
    droppedEvents: int = 0
    eventError: str = ""
    droppedFrames: int = 0
    pendingGapCount: int = 0
    pendingGapFirstSeq: int | None = None
    pendingGapLastSeq: int | None = None
    pendingGapBootId: int | None = None
    pendingGapConnectionGeneration: int | None = None
    error: str = ""
    finishedAt: str | None = None


class ScientificRecorder:
    """Loss-accounted, per-session isolated writer for accepted logical frames."""

    def __init__(self, queue_size: int = 8192):
        self.queueSize = max(64, int(queue_size))
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._event_thread: threading.Thread | None = None
        self._context: _RecordingContext | None = None
        self.state = "NOT_RECORDING"
        # Preserve top-level last-known fields for snapshot/metrics compatibility.
        self.sessionId: str | None = None
        self.directory: Path | None = None
        self.receivedFrames = 0
        self.writtenFrames = 0
        self.writtenEvents = 0
        self.droppedFrames = 0
        self.error = ""
        self.startedAt: str | None = None
        self.finishedAt: str | None = None

    def start(self, directory: str | Path, metadata: dict[str, Any] | None = None) -> dict[str, Any]:
        with self._lock:
            if self.state in {"RECORDING", "FINALIZING"}:
                raise RuntimeError("scientific recording is already active")
            if any(t is not None and t.is_alive() for t in (self._thread, self._event_thread)):
                raise RuntimeError("previous recording writer thread is still shutting down")
            target = Path(directory).expanduser()
            session_id = str(uuid.uuid4())
            if target.suffix:
                target = target.parent / f"{target.stem}-{session_id}"
            else:
                target = target / f"sensorarray-recording-{session_id}"
            target.mkdir(parents=True, exist_ok=False)
            started_at = datetime.now(timezone.utc).isoformat()
            custom_meta = dict(metadata or {})
            ctx = _RecordingContext(
                sessionId=session_id,
                directory=target,
                queue=queue.Queue(maxsize=self.queueSize),
                startedAt=started_at,
                customMetadata=custom_meta,
            )
            self._context = ctx
            self.sessionId = session_id
            self.directory = target
            self.receivedFrames = 0
            self.writtenFrames = 0
            self.writtenEvents = 0
            self.droppedFrames = 0
            self.error = ""
            self.startedAt = started_at
            self.finishedAt = None
            _write_json(
                target / "metadata.json",
                {
                    **custom_meta,
                    "schemaVersion": SESSION_SCHEMA_VERSION,
                    "sessionId": session_id,
                    "startedAt": started_at,
                    "clean": False,
                    "framesFile": "frames.jsonl.gz",
                    "eventsFile": "events.jsonl",
                    "frameCompression": "gzip",
                },
            )
            self.state = "RECORDING"
            self._thread = threading.Thread(
                target=self._thread_entry,
                args=(ctx,),
                name="SensorArrayScientificRecorder",
                daemon=True,
            )
            self._event_thread = threading.Thread(target=self._run_events, args=(ctx,), name="SensorArrayScientificEvents", daemon=True)
            self._event_thread.start()
            self._thread.start()
            return self.snapshot()

    def record_frame(
        self,
        frame: CapacitanceFrame | MeasurementFrame | MixedMeasurementFrame,
        *,
        configured_row_profile: tuple[str, ...] | None = None,
        rail: dict[str, Any] | None = None,
    ) -> bool:
        with self._lock:
            ctx = self._context
            if self.state != "RECORDING" or ctx is None:
                return False
            ctx.receivedFrames += 1
            self.receivedFrames = ctx.receivedFrames
            payload = frame_to_v3_record(
                frame,
                session_id=ctx.sessionId,
                configured_row_profile=configured_row_profile,
                rail=rail,
            )
            if ctx.pendingGapCount:
                self._flush_pending_gap_nowait(ctx)
            try:
                ctx.queue.put_nowait(("frame", payload))
                return True
            except queue.Full:
                self._note_frame_drop(ctx, payload)
                return False

    def record_event(self, kind: str, details: dict[str, Any] | None = None) -> bool:
        with self._lock:
            ctx = self._context
            if self.state != "RECORDING" or ctx is None:
                return False
            if ctx.pendingGapCount:
                self._flush_pending_gap_nowait(ctx)
            payload = {
                "schemaVersion": SESSION_SCHEMA_VERSION,
                "sessionId": ctx.sessionId,
                "kind": str(kind),
                "hostTimestampUtc": datetime.now(timezone.utc).isoformat(),
                "hostMonotonicNs": time.monotonic_ns(),
                **dict(details or {}),
            }
            try:
                ctx.eventQueue.put_nowait(("event", payload))
                return True
            except queue.Full:
                ctx.droppedEvents += 1
                ctx.eventError = "event queue full; scientific data path remains active"
                return False

    def stop(self, timeout: float = 10.0) -> dict[str, Any]:
        with self._lock:
            ctx = self._context
            if self.state == "NOT_RECORDING" or ctx is None:
                return self.snapshot()
            if self.state not in {"RECORDING", "ERROR"}:
                raise RuntimeError(f"cannot stop recorder from state {self.state}")
            self.state = "FINALIZING"
            pending_gap = self._pending_gap_payload(ctx)
        if pending_gap is not None:
            try:
                ctx.eventQueue.put(("event", pending_gap), timeout=2.0)
                with self._lock:
                    self._clear_pending_gap(ctx)
            except queue.Full:
                with self._lock:
                    self.state = "ERROR"
                    ctx.error = "recording gap event could not be finalized"
                    self.error = ctx.error
                return self.snapshot()
        try:
            ctx.queue.put(None, timeout=2.0)
            ctx.eventQueue.put(None, timeout=2.0)
        except queue.Full:
            with self._lock:
                self.state = "ERROR"
                ctx.error = "recording queue could not be finalized"
                self.error = ctx.error
            return self.snapshot()
        thread = self._thread
        event_thread = self._event_thread
        for worker in (thread, event_thread):
            if worker is not None:
                worker.join(timeout=max(0.1, float(timeout)))
        with self._lock:
            if any(worker is not None and worker.is_alive() for worker in (thread, event_thread)):
                self.state = "ERROR"
                ctx.error = "recording writer did not stop before timeout"
            elif ctx.error or ctx.eventError:
                self.state = "ERROR"
                ctx.error = ctx.error or ctx.eventError
            else:
                self.state = "NOT_RECORDING"
            self.error = ctx.error
            ctx.finishedAt = datetime.now(timezone.utc).isoformat()
            self.finishedAt = ctx.finishedAt
            self._finalize_metadata(ctx, clean=self.state == "NOT_RECORDING")
            return self.snapshot()

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            ctx = self._context
            return {
                "state": self.state,
                "schemaVersion": SESSION_SCHEMA_VERSION,
                "sessionId": ctx.sessionId if ctx else self.sessionId,
                "directory": str(ctx.directory) if ctx else (str(self.directory) if self.directory else None),
                "receivedFrames": ctx.receivedFrames if ctx else self.receivedFrames,
                "writtenFrames": ctx.writtenFrames if ctx else self.writtenFrames,
                "writtenEvents": ctx.writtenEvents if ctx else self.writtenEvents,
                "queueDepth": ctx.queue.qsize() if ctx else 0,
                "queueCapacity": self.queueSize,
                "eventQueueDepth": ctx.eventQueue.qsize() if ctx else 0,
                "droppedEvents": ctx.droppedEvents if ctx else 0,
                "eventError": ctx.eventError if ctx else "",
                "droppedFrames": ctx.droppedFrames if ctx else self.droppedFrames,
                "pendingGapFrames": ctx.pendingGapCount if ctx else 0,
                "error": ctx.error if ctx else self.error,
                "startedAt": ctx.startedAt if ctx else self.startedAt,
                "finishedAt": ctx.finishedAt if ctx else self.finishedAt,
            }

    def _thread_entry(self, ctx: _RecordingContext) -> None:
        try:
            self._run(ctx)
        except TypeError:
            # Preserve compatibility when tests replace `_run` with a zero-arg callable.
            self._run()

    def _run(self, ctx: _RecordingContext | None = None) -> None:
        if ctx is None:
            ctx = self._context
        if ctx is None:
            return
        try:
            with gzip.open(ctx.directory / "frames.jsonl.gz", "at", compresslevel=3, encoding="utf-8", newline="\n") as frames_handle:
                while True:
                    item = ctx.queue.get()
                    try:
                        if item is None:
                            frames_handle.flush()
                            return
                        kind, payload = item
                        if kind != "frame":
                            raise RuntimeError("non-frame on scientific data queue")
                        frames_handle.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n")
                        ctx.writtenFrames += 1
                        if ctx.writtenFrames % 256 == 0:
                            frames_handle.flush()
                        with self._lock:
                            if self._context is ctx:
                                self.writtenFrames = ctx.writtenFrames
                    finally:
                        ctx.queue.task_done()
        except Exception as exc:  # pragma: no cover - exercised with I/O fault injection
            with self._lock:
                ctx.error = str(exc)
                if self._context is ctx:
                    self.error = ctx.error
                    self.state = "ERROR"

    def _run_events(self, ctx: _RecordingContext) -> None:
        try:
            with (ctx.directory / "events.jsonl").open("a", encoding="utf-8", newline="\n") as handle:
                while True:
                    item = ctx.eventQueue.get()
                    try:
                        if item is None:
                            return
                        kind, payload = item
                        if kind != "event":
                            raise RuntimeError("non-event on operation event queue")
                        handle.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n")
                        handle.flush()
                        with self._lock:
                            ctx.writtenEvents += 1
                            if self._context is ctx:
                                self.writtenEvents = ctx.writtenEvents
                    finally:
                        ctx.eventQueue.task_done()
        except Exception as exc:
            with self._lock:
                ctx.eventError = str(exc)

    def _finalize_metadata(self, ctx: _RecordingContext, *, clean: bool) -> None:
        _write_json(
            ctx.directory / "metadata.json",
            {
                **ctx.customMetadata,
                "schemaVersion": SESSION_SCHEMA_VERSION,
                "sessionId": ctx.sessionId,
                "startedAt": ctx.startedAt,
                "finishedAt": ctx.finishedAt,
                "clean": bool(clean),
                "framesFile": "frames.jsonl.gz",
                "eventsFile": "events.jsonl",
                "frameCompression": "gzip",
                "droppedEvents": ctx.droppedEvents,
                "eventError": ctx.eventError,
                "receivedFrames": ctx.receivedFrames,
                "writtenFrames": ctx.writtenFrames,
                "writtenEvents": ctx.writtenEvents,
                "droppedFrames": ctx.droppedFrames,
                "pendingGapFrames": ctx.pendingGapCount,
                "error": ctx.error,
            },
        )

    def _note_frame_drop(self, ctx: _RecordingContext, payload: dict[str, Any]) -> None:
        ctx.droppedFrames += 1
        self.droppedFrames = ctx.droppedFrames
        ctx.pendingGapCount += 1
        sequence = _optional_int(payload.get("seq"))
        if ctx.pendingGapFirstSeq is None:
            ctx.pendingGapFirstSeq = sequence
            ctx.pendingGapBootId = _optional_int(payload.get("bootId"))
            ctx.pendingGapConnectionGeneration = _optional_int(payload.get("connectionGeneration"))
        ctx.pendingGapLastSeq = sequence

    def _pending_gap_payload(self, ctx: _RecordingContext) -> dict[str, Any] | None:
        if ctx.pendingGapCount <= 0:
            return None
        return {
            "schemaVersion": SESSION_SCHEMA_VERSION,
            "sessionId": ctx.sessionId,
            "kind": "RECORDING_GAP",
            "hostTimestampUtc": datetime.now(timezone.utc).isoformat(),
            "hostMonotonicNs": time.monotonic_ns(),
            "droppedFrames": ctx.pendingGapCount,
            "firstSeq": ctx.pendingGapFirstSeq,
            "lastSeq": ctx.pendingGapLastSeq,
            "bootId": ctx.pendingGapBootId,
            "connectionGeneration": ctx.pendingGapConnectionGeneration,
        }

    def _flush_pending_gap_nowait(self, ctx: _RecordingContext) -> bool:
        payload = self._pending_gap_payload(ctx)
        if payload is None:
            return True
        try:
            ctx.eventQueue.put_nowait(("event", payload))
        except queue.Full:
            return False
        self._clear_pending_gap(ctx)
        return True

    @staticmethod
    def _clear_pending_gap(ctx: _RecordingContext) -> None:
        ctx.pendingGapCount = 0
        ctx.pendingGapFirstSeq = None
        ctx.pendingGapLastSeq = None
        ctx.pendingGapBootId = None
        ctx.pendingGapConnectionGeneration = None


def frame_to_v3_record(
    frame: CapacitanceFrame | MeasurementFrame | MixedMeasurementFrame,
    *,
    session_id: str,
    configured_row_profile: tuple[str, ...] | None = None,
    rail: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Create the lossless Session V3 frame record used by recorder/export."""

    rows = int(frame.rows)
    cells = rows * 8
    physical = np.full(64, np.nan, dtype=np.float64)
    raw_fixed = np.full(64, np.nan, dtype=np.float64)
    expected = np.zeros(64, dtype=bool)
    acquired = np.zeros(64, dtype=bool)
    fresh = np.zeros(64, dtype=bool)
    valid = np.zeros(64, dtype=bool)
    error = np.zeros(64, dtype=bool)
    error_codes = np.full(64, -1, dtype=np.int16)
    error_reasons = np.full(64, "", dtype=object)
    pga = np.full(64, -1, dtype=np.int16)
    pga_bypass = np.zeros(64, dtype=bool)
    row_modes = ["NONE"] * 8
    row_units = [""] * 8
    row_scales: list[int | None] = [None] * 8
    rows_generation = rows_request_id = mode_generation = mode_request_id = None
    profile_generation = profile_request_id = None
    wire_profile = None
    identity = getattr(frame, "identity", None)

    if isinstance(frame, CapacitanceFrame):
        frame_kind = "CAP"
        row_modes[:rows] = ["CAP"] * rows
        row_units[:rows] = ["pF"] * rows
        row_scales[:rows] = [-6] * rows
        physical[:cells] = np.asarray(frame.correctedPfValues, dtype=np.float64)
        raw_fixed[:cells] = np.asarray(frame.rawFixedValues, dtype=np.float64)
        valid[:cells] = np.asarray(frame.validMask, dtype=bool)
        for row_index in range(rows):
            row_bit = 1 << row_index
            for col_index in range(8):
                device_mask = frame.primaryFreshMask if col_index < 4 else frame.secondaryFreshMask
                fresh[row_index * 8 + col_index] = bool(frame.rowFreshMask & row_bit and device_mask & row_bit)
        error[:cells] = ~valid[:cells]
        error_codes[:cells] = np.where(valid[:cells], -1, 0x14)
        error_reasons[:cells] = np.where(valid[:cells], "", "Invalid capacitance value")
        rows_generation = frame.generation
        rows_request_id = frame.requestId
        masks_known = bool(frame.acquisitionMasksKnown)
    elif isinstance(frame, MeasurementFrame):
        frame_kind = frame.mode
        row_modes[:rows] = [frame.mode] * rows
        row_units[:rows] = [frame.unit] * rows
        row_scales[:rows] = [frame.scale] * rows
        physical[:cells] = np.asarray(frame.physicalValues, dtype=np.float64)
        raw_fixed[:cells] = np.asarray(frame.rawFixedValues, dtype=np.float64)
        valid[:cells] = np.asarray(frame.validMask, dtype=bool)
        fresh[:cells] = np.asarray(frame.freshMask, dtype=bool)
        error[:cells] = np.asarray(frame.errorMask, dtype=bool)
        codes = np.asarray(frame.errorCodes, dtype=np.int16)
        error_codes[:cells] = np.where(error[:cells], codes, -1)
        error_reasons[:cells] = np.asarray(frame.errorReasons, dtype=object)
        pga[:cells] = np.asarray(frame.pgaValues, dtype=np.int16)
        pga_bypass[:cells] = np.asarray(frame.pgaBypassMask, dtype=bool)
        mode_generation = frame.generation
        mode_request_id = frame.requestId
        masks_known = bool(frame.acquisitionMasksKnown)
        rail = {
            **dict(rail or {}),
            "railValid": frame.railValid,
            "railFresh": frame.railValid,
            "railAge": frame.railAgeFrames,
            "avddUv": frame.avddUv,
            "avssUv": frame.avssUv,
            "railSpanUv": frame.avddUv - frame.avssUv,
            "railSource": "frame",
            "railReason": "ok" if frame.railValid else "rail_invalid",
            "bootId": frame.bootId,
        }
    else:
        frame_kind = "MIXED"
        wire_profile = frame.wireProfile
        profile_generation = frame.profileGeneration
        profile_request_id = frame.profileRequestId
        rows_generation = frame.rowsGeneration
        rows_request_id = frame.rowsRequestId
        masks_known = True
        for row_frame in frame.rowFrames:
            row_index = int(row_frame.row) - 1
            start = row_index * 8
            stop = start + 8
            row_modes[row_index] = row_frame.mode
            row_units[row_index] = row_frame.unit
            row_scales[row_index] = row_frame.scale
            physical[start:stop] = np.asarray(row_frame.physicalValues, dtype=np.float64)
            raw_fixed[start:stop] = np.asarray(row_frame.rawFixedValues, dtype=np.float64)
            valid[start:stop] = np.asarray(row_frame.validMask, dtype=bool)
            fresh[start:stop] = np.asarray(row_frame.freshMask, dtype=bool)
            error[start:stop] = np.asarray(row_frame.errorMask, dtype=bool)
            codes = np.asarray(row_frame.errorCodes, dtype=np.int16)
            error_codes[start:stop] = np.where(error[start:stop], codes, -1)
            error_reasons[start:stop] = np.asarray(row_frame.errorReasons, dtype=object)
            if row_frame.pgaValues is not None:
                pga[start:stop] = np.asarray(row_frame.pgaValues, dtype=np.int16)
                pga_bypass[start:stop] = np.asarray(row_frame.pgaBypassMask, dtype=bool)

    if identity is not None:
        rows_generation = rows_generation if rows_generation is not None else identity.rowsGeneration
        rows_request_id = rows_request_id if rows_request_id is not None else identity.rowsRequestId
        mode_generation = mode_generation if mode_generation is not None else identity.modeGeneration
        mode_request_id = mode_request_id if mode_request_id is not None else identity.modeRequestId
        profile_generation = profile_generation if profile_generation is not None else identity.profileGeneration
        profile_request_id = profile_request_id if profile_request_id is not None else identity.profileRequestId

    expected[:cells] = np.asarray(frame.expectedMask, dtype=bool).reshape(cells)
    acquired[:cells] = np.asarray(frame.acquiredMask, dtype=bool).reshape(cells)
    configured = list(configured_row_profile) if configured_row_profile is not None else [
        mode if mode != "NONE" else "CAP" for mode in row_modes
    ]
    host_utc = datetime.fromtimestamp(float(frame.receivedTime), timezone.utc).isoformat()
    supplied_rail = dict(rail or {})
    rail_payload = {
        **supplied_rail,
        "railValid": bool(supplied_rail.get("railValid", supplied_rail.get("valid", False))),
        "railFresh": bool(supplied_rail.get("railFresh", supplied_rail.get("fresh", False))),
        "railAge": supplied_rail.get("railAge", supplied_rail.get("age")),
        "railSource": supplied_rail.get("railSource", supplied_rail.get("source", "")),
        "railReason": supplied_rail.get("railReason", supplied_rail.get("reason", "")),
    }
    return _json_safe(
        {
            "schemaVersion": SESSION_SCHEMA_VERSION,
            "sessionId": session_id,
            "firmwareSession": identity.session if identity is not None else "",
            "configRevision": identity.revision if identity is not None else None,
            "connectionGeneration": int(frame.connectionGeneration),
            "bootId": frame.bootId,
            "deviceTimestampUs": int(frame.timestampUs),
            "hostReceivedUtc": host_utc,
            "hostWallTime": float(frame.receivedTime),
            "hostReceivedMonotonicNs": int(frame.receivedMonotonicNs),
            "seq": int(frame.seq),
            "rows": rows,
            "frameKind": frame_kind,
            "source": str(frame.sourceTransport),
            "rowsGeneration": rows_generation,
            "rowsRequestId": rows_request_id,
            "modeGeneration": mode_generation,
            "modeRequestId": mode_request_id,
            "profileGeneration": profile_generation,
            "profileRequestId": profile_request_id,
            "configuredRowProfile": configured,
            "wireRowProfile": wire_profile,
            "rowModes": row_modes,
            "rowUnits": row_units,
            "rowScales": row_scales,
            "acquisitionMasksKnown": masks_known,
            "expectedKnown": [masks_known] * 64,
            "acquiredKnown": [masks_known] * 64,
            "freshKnown": [True] * 64,
            "expected": expected.tolist(),
            "acquired": acquired.tolist(),
            "fresh": fresh.tolist(),
            "valid": valid.tolist(),
            "error": error.tolist(),
            "errorCodes": error_codes.tolist(),
            "errorReasons": error_reasons.tolist(),
            "pga": pga.tolist(),
            "pgaBypass": pga_bypass.tolist(),
            "rawFixed": raw_fixed.tolist(),
            "physicalValues": physical.tolist(),
            "rail": rail_payload,
        }
    )


def _json_safe(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, np.ndarray)):
        return [_json_safe(item) for item in list(value)]
    if isinstance(value, (np.bool_, bool)):
        return bool(value)
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating, float)):
        number = float(value)
        return number if math.isfinite(number) else None
    return value


def _optional_int(value: Any) -> int | None:
    try:
        return None if value is None else int(value)
    except (TypeError, ValueError):
        return None


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(json.dumps(_json_safe(payload), ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")


__all__ = ["RawRecordingWriter", "ScientificRecorder", "frame_to_v3_record"]
