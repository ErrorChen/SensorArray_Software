from __future__ import annotations

import time
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from sensorarray_app.app.configuration import AppConfiguration
from sensorarray_app.domain.models import (
    CommandTransactionEvent,
    MeasurementFrame,
    TransportEnvelope,
)
from sensorarray_app.protocol.registry import ProtocolRegistry
from sensorarray_app.services.command_service import CommandService
from sensorarray_backend.app import create_app
from sensorarray_backend.core.runtime import BackendRuntime
from sensorarray_backend.core.snapshot import snapshot_payload

from tests.python.measurement_test_helpers import PROFILE, command_event, mixed_frame


def test_row_profile_transaction_is_atomic_strict_and_times_out_without_fabricating_apply():
    service = CommandService()
    sent: list[str] = []
    service.request_row_modes(PROFILE, sent.append)
    assert sent == ["ROWMODES=RVVCCVVR"]
    assert service.appliedRowModes == ("CAP",) * 8
    assert service.pendingRowModes == PROFILE

    service.handle(command_event("accepted", 62, requested=PROFILE))
    assert service.rowModeTransitionState == "accepted"
    service.handle(command_event("accepted", 63, requested=PROFILE))
    assert service.rowModeRequestId == 62
    assert service.snapshot()["latestCommand"]["firmwareId"] == 62
    service.handle(command_event("applied", 99, applied=PROFILE, generation=11, seq=201))
    assert service.appliedRowModes == ("CAP",) * 8
    assert service.pendingRowModes == PROFILE

    wrong_profile = ("CAP", "RES", "VOLT", "CAP", "RES", "VOLT", "CAP", "RES")
    rejected = service.handle(command_event("applied", 62, applied=wrong_profile, generation=11, seq=201))
    assert rejected["rejectedMismatchedValue"] is True
    assert service.appliedRowModes == ("CAP",) * 8
    assert service.pendingRowModes == PROFILE
    assert service.snapshot()["latestCommand"]["state"] == "ACCEPTED"

    result = service.handle(command_event("applied", 62, applied=PROFILE, generation=11, seq=201))
    assert result["rowModesApplied"] is True
    assert service.appliedRowModes == PROFILE
    assert service.pendingRowModes is None
    assert (service.rowModeRequestId, service.rowModeGeneration, service.rowModeFrameSeq) == (62, 11, 201)

    next_profile = ("CAP", "RES", "VOLT", "CAP", "RES", "VOLT", "CAP", "RES")
    service.request_row_modes(next_profile, lambda _command: None)
    service.timeout_old(seconds=-1.0)
    assert service.rowModeTransitionState == "outcome_unknown"
    assert service.appliedRowModes == PROFILE
    assert service.pendingRowModes == next_profile
    assert "RMAPP" in service.rowModeError


def test_row_profile_error_requires_matching_non_null_firmware_id_after_rmack():
    service = CommandService()
    service.request_row_modes(PROFILE, lambda _command: None)
    service.handle(command_event("accepted", 62, requested=PROFILE))

    service.handle(command_event("failed", None, requested=PROFILE, error="missing_id"))
    service.handle(command_event("failed", 99, requested=PROFILE, error="wrong_id"))
    wrong_profile = ("CAP", "RES", "VOLT", "CAP", "RES", "VOLT", "CAP", "RES")
    rejected = service.handle(command_event("failed", 62, requested=wrong_profile, error="wrong_profile"))
    assert rejected["rejectedMismatchedValue"] is True
    assert service.pendingRowModes == PROFILE
    assert service.rowModeTransitionState == "accepted"

    service.handle(command_event("failed", 62, requested=PROFILE, error="route"))
    assert service.pendingRowModes is None
    assert service.rowModeTransitionState == "error"
    assert service.rowModeError == "route"


def test_mode_and_row_profile_transactions_reject_missing_request_ids():
    service = CommandService()
    service.request_mode("VOLT", lambda _command: None)
    missing_mode_ack = CommandTransactionEvent(
        commandType="mode",
        phase="accepted",
        requestId=None,
        requestedValue="VOLT",
    )
    missing_mode_app = CommandTransactionEvent(
        commandType="mode",
        phase="applied",
        requestId=None,
        requestedValue="VOLT",
        appliedValue="VOLT",
        generation=7,
        frameSeq=8,
    )
    assert service.handle(missing_mode_ack)["rejectedMissingRequestId"] is True
    assert service.handle(missing_mode_app)["rejectedMissingRequestId"] is True
    assert service.appliedMode == "CAP"
    assert service.pendingMode == "VOLT"
    assert service.transitionState == "requested"

    service = CommandService()
    service.request_row_modes(PROFILE, lambda _command: None)
    missing_row_ack = command_event("accepted", None, requested=PROFILE)
    missing_row_app = command_event("applied", None, applied=PROFILE, generation=11, seq=201)
    assert service.handle(missing_row_ack)["rejectedMissingRequestId"] is True
    assert service.handle(missing_row_app)["rejectedMissingRequestId"] is True
    assert service.appliedRowModes == ("CAP",) * 8
    assert service.pendingRowModes == PROFILE
    assert service.rowModeTransitionState == "requested"


@pytest.mark.parametrize("command_type", ["mode", "row_modes"])
@pytest.mark.parametrize(("generation", "seq"), [(None, 8), (7, None), (-1, 8), (7, -1)])
def test_applied_mode_transactions_require_complete_nonnegative_boundary(
    command_type: str,
    generation: int | None,
    seq: int | None,
):
    service = CommandService()
    if command_type == "mode":
        service.request_mode("VOLT", lambda _command: None)
        service.handle(
            CommandTransactionEvent(
                commandType="mode",
                phase="accepted",
                requestId=42,
                requestedValue="VOLT",
            )
        )
        event = CommandTransactionEvent(
            commandType="mode",
            phase="applied",
            requestId=42,
            requestedValue="VOLT",
            appliedValue="VOLT",
            generation=generation,
            frameSeq=seq,
        )
    else:
        service.request_row_modes(PROFILE, lambda _command: None)
        service.handle(command_event("accepted", 62, requested=PROFILE))
        event = command_event("applied", 62, applied=PROFILE, generation=generation, seq=seq)

    assert service.handle(event)["rejectedMissingBoundary"] is True
    if command_type == "mode":
        assert service.pendingMode == "VOLT"
        assert service.appliedMode == "CAP"
    else:
        assert service.pendingRowModes == PROFILE
        assert service.appliedRowModes == ("CAP",) * 8


def test_mode_and_row_profile_requests_are_mutually_exclusive_while_pending():
    service = CommandService()
    service.request_mode("VOLT", lambda _command: None)
    with pytest.raises(RuntimeError, match="measurement mode transaction"):
        service.request_mode("RES", lambda _command: None)
    with pytest.raises(RuntimeError, match="measurement mode transaction"):
        service.request_row_modes(PROFILE, lambda _command: None)

    other = CommandService()
    other.request_row_modes(PROFILE, lambda _command: None)
    with pytest.raises(RuntimeError, match="row-mode profile transaction"):
        other.request_row_modes(("RES",) * 8, lambda _command: None)
    with pytest.raises(RuntimeError, match="row-mode profile transaction"):
        other.request_mode("VOLT", lambda _command: None)


def test_global_mapp_sets_all_rows_without_forging_independent_profile_generation():
    service = CommandService()
    service.request_mode("RES", lambda _command: None)
    service.handle(
        CommandTransactionEvent(
            commandType="mode",
            phase="accepted",
            requestId=42,
            requestedValue="RES",
        )
    )
    result = service.handle(
        CommandTransactionEvent(
            commandType="mode",
            phase="applied",
            requestId=42,
            requestedValue="RES",
            appliedValue="RES",
            generation=9,
            frameSeq=301,
        )
    )
    assert result["modeApplied"] is True
    assert service.appliedRowModes == ("RES",) * 8
    assert (service.rowModeRequestId, service.rowModeGeneration, service.rowModeFrameSeq) == (42, None, 301)
    assert service.rowModeTransitionState == "applied"
    assert service.rowModeError == ""


def test_remote_global_mapp_cannot_complete_or_steal_pending_row_profile_identity():
    service = CommandService()
    service.request_row_modes(PROFILE, lambda _command: None)
    service.handle(command_event("accepted", 62, requested=PROFILE))

    # Model a transaction initiated by another host/controller. It can change
    # the device's applied all-row profile, but it is not the pending RMAPP.
    service.pendingMode = "VOLT"
    service.modeRequestId = 71
    service.transitionState = "accepted"
    result = service.handle(
        CommandTransactionEvent(
            commandType="mode",
            phase="applied",
            requestId=71,
            requestedValue="VOLT",
            appliedValue="VOLT",
            generation=12,
            frameSeq=400,
        )
    )
    assert result["modeApplied"] is True
    assert service.appliedRowModes == ("VOLT",) * 8
    assert service.pendingRowModes == PROFILE
    assert service.rowModeRequestId == 62
    assert service.rowModeTransitionState == "accepted"


def test_mode_and_row_profile_generations_remain_independent_across_mapp_then_rmapp():
    fixture = Path(__file__).resolve().parents[1] / "fixtures" / "current_protocol" / "volt_rows2_mixed.txt"
    envelope = TransportEnvelope(
        source="replay",
        channel="data",
        deviceId="DIVERGED_GENERATIONS",
        sessionGeneration=0,
        receivedMonotonicNs=time.monotonic_ns(),
        receivedWallTime=time.time(),
        rawPayload=fixture.read_bytes(),
    )
    voltage_frame = next(event for event in ProtocolRegistry().feed(envelope) if isinstance(event, MeasurementFrame))
    runtime = BackendRuntime(AppConfiguration())
    runtime.commands.request_mode("VOLT", lambda _command: None)
    runtime._handle_event(
        CommandTransactionEvent(
            commandType="mode",
            phase="accepted",
            requestId=voltage_frame.requestId,
            requestedValue="VOLT",
        )
    )
    runtime._handle_event(
        CommandTransactionEvent(
            commandType="mode",
            phase="applied",
            requestId=voltage_frame.requestId,
            requestedValue="VOLT",
            appliedValue="VOLT",
            generation=voltage_frame.generation,
            frameSeq=voltage_frame.seq,
        )
    )
    runtime._handle_event(voltage_frame)
    after_mode = snapshot_payload(runtime)
    assert after_mode["measurement"]["generation"] == voltage_frame.generation
    assert after_mode["measurement"]["rowProfile"]["generation"] is None
    assert after_mode["frame"]["profileGeneration"] is None
    assert after_mode["frame"]["profileRequestId"] == voltage_frame.requestId

    runtime.commands.request_row_modes(PROFILE, lambda _command: None)
    runtime._handle_event(command_event("accepted", 62, requested=PROFILE))
    runtime._handle_event(command_event("applied", 62, applied=PROFILE, generation=17, seq=400))
    authoritative_mixed = replace(
        mixed_frame(401),
        profileGeneration=17,
        profileRequestId=62,
    )
    runtime._handle_event(authoritative_mixed)
    after_row_modes = snapshot_payload(runtime)
    assert after_row_modes["measurement"]["generation"] == voltage_frame.generation
    assert after_row_modes["measurement"]["rowProfile"]["generation"] == 17
    assert after_row_modes["frame"]["profileGeneration"] == 17


def test_pending_row_profile_data_frame_neither_commits_nor_bypasses_rmapp():
    fixture = Path(__file__).resolve().parents[1] / "fixtures" / "current_protocol" / "volt_rows2_mixed.txt"
    envelope = TransportEnvelope(
        source="replay",
        channel="data",
        deviceId="ROW_PROFILE_PENDING",
        sessionGeneration=0,
        receivedMonotonicNs=time.monotonic_ns(),
        receivedWallTime=time.time(),
        rawPayload=fixture.read_bytes(),
    )
    voltage_frame = next(
        event for event in ProtocolRegistry().feed(envelope)
        if isinstance(event, MeasurementFrame)
    )
    runtime = BackendRuntime(AppConfiguration())
    runtime.commands.request_row_modes(("VOLT",) * 8, lambda _command: None)
    runtime._handle_event(command_event("accepted", voltage_frame.requestId, requested=("VOLT",) * 8))

    runtime._handle_event(voltage_frame)
    assert runtime.commands.pendingRowModes == ("VOLT",) * 8
    assert runtime.commands.appliedRowModes == ("CAP",) * 8
    assert runtime.matrixStore.snapshot().seq is None

    runtime._handle_event(
        command_event(
            "applied",
            voltage_frame.requestId,
            applied=("VOLT",) * 8,
            generation=voltage_frame.generation,
            seq=voltage_frame.seq,
        )
    )
    runtime._handle_event(voltage_frame)
    assert runtime.commands.appliedRowModes == ("VOLT",) * 8
    assert runtime.matrixStore.snapshot().seq == voltage_frame.seq


def test_failed_row_profile_cannot_be_completed_by_later_mixed_data():
    runtime = BackendRuntime(AppConfiguration())
    runtime.commands.request_row_modes(PROFILE, lambda _command: None)
    runtime._handle_event(command_event("accepted", 62, requested=PROFILE))
    runtime._handle_event(command_event("failed", 62, requested=PROFILE, error="route"))

    runtime._handle_event(mixed_frame(201))
    assert runtime.commands.rowModeTransitionState == "error"
    assert runtime.commands.appliedRowModes == ("CAP",) * 8
    assert runtime.commands.rowModeGeneration is None
    assert runtime.matrixStore.snapshot().seq is None
    assert runtime.matrixStore.rejectedWrongMode == 1


def test_failed_global_mode_cannot_be_completed_by_later_measurement_data():
    fixture = Path(__file__).resolve().parents[1] / "fixtures" / "current_protocol" / "volt_rows2_mixed.txt"
    envelope = TransportEnvelope(
        source="replay",
        channel="data",
        deviceId="MODE_FAILED",
        sessionGeneration=0,
        receivedMonotonicNs=time.monotonic_ns(),
        receivedWallTime=time.time(),
        rawPayload=fixture.read_bytes(),
    )
    voltage_frame = next(event for event in ProtocolRegistry().feed(envelope) if isinstance(event, MeasurementFrame))
    runtime = BackendRuntime(AppConfiguration())
    runtime.commands.request_mode("VOLT", lambda _command: None)
    runtime._handle_event(
        CommandTransactionEvent(
            commandType="mode",
            phase="accepted",
            requestId=voltage_frame.requestId,
            requestedValue="VOLT",
        )
    )
    runtime._handle_event(
        CommandTransactionEvent(
            commandType="mode",
            phase="failed",
            requestId=voltage_frame.requestId,
            requestedValue="VOLT",
            error="route",
        )
    )

    runtime._handle_event(voltage_frame)
    assert runtime.commands.transitionState == "error"
    assert runtime.commands.appliedMode == "CAP"
    assert runtime.commands.modeGeneration is None
    assert runtime.matrixStore.snapshot().seq is None
    assert runtime.matrixStore.rejectedWrongMode == 1


@pytest.mark.parametrize("rows", range(1, 9))
def test_rows_and_setup_profile_accept_every_integer_one_through_eight(rows: int):
    app = create_app(AppConfiguration())
    with TestClient(app) as client:
        response = client.post("/api/rows", json={"rows": rows})
        profile = client.get("/api/setup/profile").json()
        profile["acquisition"]["rows"] = rows
        profile["acquisition"]["rowModes"] = list(PROFILE)
        applied = client.post("/api/setup/profile", json=profile)
    assert response.status_code == 200
    assert response.json()["rows"] == rows
    assert applied.status_code == 200
    assert applied.json()["profile"]["schemaVersion"] == 3
    assert applied.json()["profile"]["acquisition"]["rows"] == rows
    assert applied.json()["profile"]["acquisition"]["rowModes"] == list(PROFILE)


def test_row_modes_api_sends_one_atomic_command_and_get_reports_pending_then_applied():
    class FakeTransport:
        def __init__(self):
            self.commands: list[str] = []

        def send_command(self, command: str) -> None:
            self.commands.append(command)

        def stop(self) -> None:
            return None

    app = create_app(AppConfiguration())
    with TestClient(app) as client:
        runtime = app.state.runtime
        fake = FakeTransport()
        runtime.transport.current = fake
        runtime.transport.status.update({"transport": "ble", "state": "STREAMING", "sessionGeneration": 0})
        response = client.post("/api/measurement/row-modes", json={"modes": list(PROFILE)})
        pending = client.get("/api/measurement/row-modes").json()
        runtime._handle_event(command_event("accepted", 62, requested=PROFILE))
        runtime._handle_event(command_event("applied", 62, applied=PROFILE, generation=11, seq=201))
        applied = client.get("/api/measurement/row-modes").json()
    assert response.status_code == 200
    assert fake.commands == ["ROWMODES=RVVCCVVR"]
    assert pending["modes"] == ["CAP"] * 8
    assert pending["rowProfile"]["pendingModes"] == list(PROFILE)
    assert applied["modes"] == list(PROFILE)
    assert applied["rowProfile"]["pendingModes"] is None
    assert applied["rowProfile"]["generation"] == 11


def test_homogeneous_rmapp_snapshot_updates_effective_global_mode_without_forging_generation():
    fixture = Path(__file__).resolve().parents[1] / "fixtures" / "current_protocol" / "volt_rows2_mixed.txt"
    envelope = TransportEnvelope(
        source="replay",
        channel="data",
        deviceId="ROW_PROFILE_SNAPSHOT",
        sessionGeneration=0,
        receivedMonotonicNs=time.monotonic_ns(),
        receivedWallTime=time.time(),
        rawPayload=fixture.read_bytes(),
    )
    voltage_frame = next(event for event in ProtocolRegistry().feed(envelope) if isinstance(event, MeasurementFrame))
    runtime = BackendRuntime(AppConfiguration())
    runtime.commands.request_row_modes(("VOLT",) * 8, lambda _command: None)
    runtime._handle_event(command_event("accepted", voltage_frame.requestId, requested=("VOLT",) * 8))
    runtime._handle_event(
        command_event(
            "applied",
            voltage_frame.requestId,
            applied=("VOLT",) * 8,
            generation=voltage_frame.generation,
            seq=voltage_frame.seq,
        )
    )
    runtime._handle_event(voltage_frame)
    payload = snapshot_payload(runtime)

    assert payload["measurement"]["appliedMode"] == "VOLT"
    assert payload["measurement"]["transitionState"] == "applied_by_row_profile"
    assert payload["measurement"]["generation"] is None
    assert payload["measurement"]["rowProfile"]["appliedModes"] == ["VOLT"] * 8
    assert payload["measurement"]["rowProfile"]["generation"] == voltage_frame.generation
    assert payload["measurement"]["rowProfile"]["requestId"] == voltage_frame.requestId
    assert payload["matrix"]["mode"] == "VOLT"
    assert payload["matrix"]["quantity"] == "voltage"
    assert payload["matrix"]["modeByRow"] == ["VOLT"] * 8
    assert payload["frame"]["profileGeneration"] == voltage_frame.generation
    assert payload["frame"]["profileRequestId"] == voltage_frame.requestId
    # `rail=1` is the firmware-authoritative age-policy result.  Its cached
    # age may be non-zero without making the newly received telemetry stale.
    assert voltage_frame.railAgeFrames == 3
    assert runtime.telemetry.railTelemetry is not None
    assert runtime.telemetry.railTelemetry.valid is True
    assert runtime.telemetry.railTelemetry.fresh is True
    assert runtime.telemetry.railTelemetry.age == 3
