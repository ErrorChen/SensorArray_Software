from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, WebSocket, WebSocketDisconnect

from sensorarray_backend.api.dependencies import get_runtime
from sensorarray_backend.core.history import history_payload
from sensorarray_backend.core.json_sanitize import strict_json_dumps
from sensorarray_backend.core.runtime import BackendRuntime
from sensorarray_backend.core.snapshot import websocket_snapshot
from sensorarray_backend.core.websocket_metrics import websocket_metrics

router = APIRouter()

WS_SEND_TIMEOUT_S = 2.0


def _snapshot_cache_key(runtime: BackendRuntime) -> tuple:
    snap = runtime.matrixStore.snapshot()
    baseline = runtime.ui.baseline
    offsets = runtime.offsets_payload()
    return (
        int(snap.revision),
        int(runtime.matrixStore.history.revision),
        int(runtime.ui.selectionRevision),
        int(runtime.ui.clearRevision),
        runtime.ui.displayMode.value,
        runtime.ui.pendingDisplayMode.value if runtime.ui.pendingDisplayMode else None,
        runtime.ui.voltageReference,
        bool(runtime.ui.paused),
        bool(runtime.ui.freezeColor),
        bool(runtime.ui.cellText),
        str(runtime.ui.unitMode),
        float(runtime.ui.circuitOffsetPf),
        int(runtime.ui.trendLatestN),
        baseline.frameCount if baseline else 0,
        runtime.baseline_status_code(),
        tuple(tuple(row) for row in offsets),
        int(runtime.commands.sessionGeneration),
        int(runtime.commands.connectionGeneration),
        runtime.commands.syncState,
        runtime.commands.transitionState,
        runtime.commands.rowModeTransitionState,
        getattr(runtime.commands.currentAuthority, "revision", None),
        getattr(runtime.commands.currentAuthority, "sessionId", ""),
        str(runtime.transport.status.get("state", "")),
        int(runtime.transport.status.get("reconnectAttempt", 0) or 0),
        runtime.recorder.state,
        runtime.recorder.writtenFrames,
        int(runtime.rawLogs.revision) if hasattr(runtime.rawLogs, "revision") else len(getattr(runtime.rawLogs, "entries", ())),
        len(getattr(runtime, "adsFaults", ())),
        runtime.synchronizer.status.state,
        runtime.synchronizer.status.phase,
    )


def _history_cache_key(runtime: BackendRuntime) -> tuple:
    snap = runtime.matrixStore.snapshot()
    baseline = runtime.ui.baseline
    offsets = runtime.offsets_payload()
    return (
        int(runtime.matrixStore.history.revision),
        int(snap.revision),
        int(runtime.ui.trendLatestN),
        int(runtime.ui.selectionRevision),
        runtime.ui.displayMode.value,
        runtime.ui.voltageReference,
        baseline.frameCount if baseline else 0,
        tuple(tuple(row) for row in offsets),
        snap.mode,
    )


@router.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket, runtime: BackendRuntime = Depends(get_runtime)) -> None:
    await websocket.accept()
    websocket_metrics.connected()
    last_history_key: tuple | None = None
    last_history_json: str = ""
    try:
        while True:
            snapshot_text = strict_json_dumps(websocket_snapshot(runtime))
            await asyncio.wait_for(websocket.send_text(snapshot_text), timeout=WS_SEND_TIMEOUT_S)

            history_key = _history_cache_key(runtime)
            if history_key != last_history_key:
                history = history_payload(runtime)
                last_history_json = strict_json_dumps({"type": "history", "payload": history})
                last_history_key = history_key
                await asyncio.wait_for(websocket.send_text(last_history_json), timeout=WS_SEND_TIMEOUT_S)
            await asyncio.sleep(0.1)
    except (WebSocketDisconnect, ConnectionResetError, BrokenPipeError, asyncio.TimeoutError):
        return
    finally:
        websocket_metrics.disconnected()
