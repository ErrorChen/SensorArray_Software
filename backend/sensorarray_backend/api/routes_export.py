from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask
from pathlib import Path
import tempfile
from sensorarray_backend.core.session_data.recording_archive import write_recording_archive

from sensorarray_backend.api.dependencies import get_runtime
from sensorarray_backend.core.runtime import BackendRuntime
from sensorarray_backend.core.session_data import normalise_session_format

router = APIRouter(prefix="/api/export")


@router.get("/session")
def export_session(format: str = "h5", runtime: BackendRuntime = Depends(get_runtime)) -> Response:
    try:
        selected = normalise_session_format(format)
        data, media_type, extension = runtime.export_session_file(selected)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    headers = {"Content-Disposition": f'attachment; filename="sensorarray-session.{extension}"'}
    return Response(content=data, media_type=media_type, headers=headers)


@router.get("/recording")
def export_recording(runtime: BackendRuntime = Depends(get_runtime)) -> FileResponse:
    status = runtime.recorder.snapshot()
    if status.get("state") != "NOT_RECORDING" or not status.get("directory"):
        raise HTTPException(status_code=400, detail="Finalise a scientific recording first")
    with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as temp:
        destination = Path(temp.name)
    try:
        write_recording_archive(Path(status["directory"]), destination)
    except Exception as exc:
        destination.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return FileResponse(destination, filename="sensorarray-recording.zip", media_type="application/zip", background=BackgroundTask(destination.unlink, missing_ok=True))
