from __future__ import annotations

from dataclasses import replace

import pytest

from sensorarray_app.app.configuration import AppConfiguration
from sensorarray_app.services.command_service import CommandService
from sensorarray_app.store.matrix_store import MatrixStore
from sensorarray_backend.core.runtime import BackendRuntime

from tests.python.measurement_test_helpers import (
    _cap_frame,
    _command_event,
    _CommandTransport,
    _dispatch_log,
    _measurement_fixture,
)


def test_rows_legacy_and_generic_compatibility_events_count_one_wire_terminal_once():
    runtime = BackendRuntime(AppConfiguration())
    runtime.commands.request_rows(4, lambda _command: None)

    _dispatch_log(runtime, "RCMD,id=8,old=8,req=4,generation=2,status=accepted")
    _dispatch_log(runtime, "RAPP,id=8,seq=90,old=8,new=4,gen=3,status=applied")

    latest = runtime.commands.snapshot()["latestCommand"]
    assert latest["state"] == "APPLIED"
    assert latest["terminalCount"] == 1
    assert runtime.commands.protocolWarnings == []


def test_degraded_none_state_is_typed_without_crashing_or_inventing_a_mode():
    runtime = BackendRuntime(AppConfiguration())
    runtime.commands.resync_authoritative(mode="VOLT", rows=8, row_modes=("VOLT",) * 8)

    _dispatch_log(
        runtime,
        "MODE,state=DEGRADED,active=NONE,pending=NONE,gen=3,rid=2,seq=9140,profile=VVVVVVVV,route=SAFE",
    )

    measurement = runtime.commands.measurement_snapshot()
    assert measurement["appliedMode"] == "VOLT"
    assert measurement["authoritativeStateKnown"] is False
    assert measurement["syncState"] == "device_degraded"
    assert measurement["resyncRequired"] is True
    assert measurement["transitionState"] == "error"
    assert "active=NONE" in measurement["error"]


def test_bare_recover_correlates_firmware_default_level_and_retains_wire_audit():
    runtime = BackendRuntime(AppConfiguration())
    transport = _CommandTransport()
    runtime.transport.current = transport
    runtime.transport.status.update({"transport": "serial", "state": "STREAMING", "sessionGeneration": 0})

    runtime.request_recover()
    assert transport.commands == ["RECOVER"]
    _dispatch_log(runtime, "RACK,cmd=RECOVER,id=71,level=1,state=accepted")
    runtime.commands.timeout_old(seconds=-1.0)
    _dispatch_log(runtime, "RAPP,cmd=RECOVER,id=71,level=1,state=applied,err=0x0")

    latest = runtime.commands.snapshot()["latestCommand"]
    assert latest["requestedValue"] == {"level": 1}
    assert latest["firmwareId"] == 71
    assert latest["state"] == "COMPLETED"
    assert latest["timeoutObserved"] is True
    assert latest["error"] == ""
    assert latest["acceptedMessage"].startswith("RACK,cmd=RECOVER,id=71")
    assert latest["terminalMessage"].startswith("RAPP,cmd=RECOVER,id=71")
    assert runtime.commands.protocolWarnings == []


def test_mode_transaction_never_commits_on_mack_and_requires_matching_mapp() -> None:
    sent: list[str] = []
    service = CommandService()
    service.request_mode("VOLT", sent.append)
    assert sent == ["MODE=VOLT"]
    assert service.appliedMode == "CAP"
    assert service.pendingMode == "VOLT"

    service.handle(_command_event("mode", "accepted", 42, requested="VOLT"))
    assert service.appliedMode == "CAP"
    assert service.pendingMode == "VOLT"
    assert service.transitionState == "accepted"

    service.handle(_command_event("mode", "accepted", 41, requested="RES"))
    assert service.pendingMode == "VOLT"
    assert service.modeRequestId == 42
    service.handle(_command_event("mode", "accepted", 43, requested="VOLT"))
    assert service.modeRequestId == 42

    service.handle(_command_event("mode", "applied", 99, requested="VOLT", applied="VOLT", generation=7, seq=8))
    assert service.appliedMode == "CAP"
    assert service.pendingMode == "VOLT"

    applied = service.handle(
        _command_event("mode", "applied", 42, requested="VOLT", applied="VOLT", generation=7, seq=8)
    )
    assert applied["modeApplied"] is True
    assert service.appliedMode == "VOLT"
    assert service.pendingMode is None
    assert (service.modeRequestId, service.modeGeneration, service.modeFrameSeq) == (42, 7, 8)


def test_mode_error_keeps_last_applied_value_but_releases_pending_gate() -> None:
    service = CommandService()
    service.request_mode("VOLT", lambda _command: None)
    service.handle(_command_event("mode", "accepted", 42, requested="VOLT"))
    service.handle(
        _command_event("mode", "failed", 42, requested="VOLT", state="SAFE", error="0x103")
    )
    assert service.appliedMode == "CAP"
    assert service.pendingMode is None
    assert service.transitionState == "error"
    assert service.deviceState == "SAFE"
    assert "SAFE" in service.modeError
    assert "0x103" in service.modeError


def test_new_transport_generation_preserves_stale_mode_and_ignores_old_session_apply() -> None:
    service = CommandService()
    service.observe_mode_frame("VOLT", 7, 42, 8)
    assert service.appliedMode == "VOLT"
    service.reset_session(5)
    # A new host transport epoch is not evidence that the MCU rebooted or
    # returned to CAP. Preserve the last known value as stale until bootstrap
    # queries establish authoritative state.
    assert service.appliedMode == "VOLT"
    assert service.authoritativeStateKnown is False
    assert service.resyncRequired is True
    ignored = service.handle(
        _command_event(
            "mode", "applied", 42, requested="VOLT", applied="VOLT", generation=7, seq=8,
            session_generation=4,
        )
    )
    assert ignored["ignoredOldSession"] is True
    assert service.appliedMode == "VOLT"


def test_modern_store_rejects_preboundary_old_generation_and_wrong_request_id() -> None:
    frame = _measurement_fixture("volt_rows2_mixed.txt")
    store = MatrixStore()
    store.apply_measurement_mode("VOLT", frame.generation, frame.requestId, frame.seq)
    assert store.add_measurement(frame)
    initial_revision = store.snapshot().revision

    assert not store.add_measurement(replace(frame, seq=9, generation=6))
    assert not store.add_measurement(replace(frame, seq=9, requestId=99))
    assert not store.add_measurement(replace(frame, seq=7))
    # Rejected frames do not replace measurement data, but quarantine is
    # observable UI state and therefore advances the snapshot revision.
    rejected_snapshot = store.snapshot()
    assert rejected_snapshot.revision == initial_revision + 3
    assert rejected_snapshot.seq == frame.seq
    assert rejected_snapshot.matrix[0, 0] == pytest.approx(frame.physicalValues[0])
    assert rejected_snapshot.quarantinedReason == "GENERATION_MISMATCH"
    assert store.rejectedStaleGeneration == 2
    assert store.rejectedBeforeBoundary == 1

    changed_values = frame.physicalValues.copy()
    changed_values[0] = 0.5
    assert store.add_measurement(replace(frame, seq=10, physicalValues=changed_values))
    assert store.snapshot().matrix[0, 0] == pytest.approx(0.5)
    assert store.snapshot().quarantinedReason == ""


def test_resync_with_unknown_profile_identity_preserves_modern_mode_gate() -> None:
    frame = _measurement_fixture("volt_rows2_mixed.txt")
    store = MatrixStore()
    store.complete_resync(
        mode="VOLT",
        rows=frame.rows,
        row_modes=("VOLT",) * 8,
        rows_generation=None,
        rows_request_id=None,
        rows_frame_seq=None,
        mode_generation=frame.generation,
        mode_request_id=frame.requestId,
        profile_generation=None,
        profile_request_id=None,
    )

    assert store.add_measurement(frame)
    assert not store.add_measurement(replace(frame, seq=frame.seq + 1, generation=frame.generation - 1))
    assert store.rejectedStaleGeneration == 1
    assert store.snapshot().seq == frame.seq


def test_late_old_mode_frame_cannot_reverse_a_mapp_applied_mode() -> None:
    runtime = BackendRuntime(AppConfiguration())
    runtime.commands.request_mode("VOLT", lambda _command: None)
    runtime._handle_event(_command_event("mode", "accepted", 42, requested="VOLT"))
    runtime._handle_event(
        _command_event(
            "mode", "applied", 42, requested="VOLT", applied="VOLT", generation=7, seq=8
        )
    )
    assert runtime.commands.appliedMode == "VOLT"

    runtime._handle_event(_measurement_fixture("res_rows1_mixed.txt"))
    assert runtime.commands.appliedMode == "VOLT"
    assert runtime.matrixStore.appliedMode == "VOLT"
    assert runtime.matrixStore.snapshot().seq is None
    assert runtime.matrixStore.rejectedWrongMode == 1

    runtime._handle_event(_measurement_fixture("volt_rows2_mixed.txt"))
    assert runtime.matrixStore.snapshot().seq == 8


def test_replay_can_observe_multiple_distinct_mode_transactions_in_one_session() -> None:
    runtime = BackendRuntime(AppConfiguration())
    runtime.commands.reset_session(0)
    for event in (
        _command_event("mode", "accepted", 42, old="CAP", requested="VOLT"),
        _command_event("mode", "applied", 42, old="CAP", requested="VOLT", applied="VOLT", generation=7, seq=8),
        _command_event("mode", "accepted", 43, old="VOLT", requested="RES"),
        _command_event("mode", "applied", 43, old="VOLT", requested="RES", applied="RES", generation=8, seq=9),
        _command_event("mode", "accepted", 44, old="RES", requested="CAP"),
        _command_event("mode", "applied", 44, old="RES", requested="CAP", applied="CAP", generation=9, seq=10),
    ):
        runtime._handle_event(event)
    assert runtime.commands.appliedMode == "CAP"
    assert runtime.commands.modeRequestId == 44
    assert runtime.commands.modeGeneration == 9


def test_replay_vr_boundary_does_not_invent_rows_sequence_before_cap_return() -> None:
    runtime = BackendRuntime(AppConfiguration())
    runtime.matrixStore.reset_session()
    runtime._handle_event(_measurement_fixture("res_rows1_mixed.txt"))
    assert runtime.matrixStore.snapshot().seq == 9

    runtime._handle_event(_command_event("mode", "accepted", 44, old="RES", requested="CAP"))
    runtime._handle_event(
        _command_event(
            "mode",
            "applied",
            44,
            old="RES",
            requested="CAP",
            applied="CAP",
            generation=9,
            seq=1,
        )
    )
    runtime._handle_event(_cap_frame(1, generation=12, request_id=9))

    snapshot = runtime.matrixStore.snapshot()
    assert snapshot.mode == "CAP"
    assert snapshot.seq == 1
    assert snapshot.quarantinedReason == ""


def test_cap_mode_boundary_uses_sequence_not_cap_rows_generation_or_request_id() -> None:
    store = MatrixStore()
    store.apply_measurement_mode("CAP", generation=55, request_id=99, frame_seq=20)
    assert not store.add_capacitance(_cap_frame(19, generation=55, request_id=99))
    assert store.add_capacitance(_cap_frame(20, generation=999, request_id=888))
    snapshot = store.snapshot()
    assert snapshot.mode == "CAP"
    assert snapshot.seq == 20
    assert snapshot.firmwareGeneration == 999
    assert snapshot.requestId == 888


@pytest.mark.parametrize(
    ("avdd_uv", "avss_uv"),
    [(0, -2_500_000), (3_300_000, 0), (3_300_000, -100_000), (4_000_000, -2_500_001)],
)
def test_rail_configuration_rejects_bad_sign_or_span(avdd_uv: int, avss_uv: int) -> None:
    with pytest.raises(ValueError):
        CommandService().request_rail(avdd_uv, avss_uv, lambda _command: None)


def test_voltage_request_sends_only_mode_and_mapp_remains_the_commit_boundary() -> None:
    runtime = BackendRuntime(AppConfiguration())
    transport = _CommandTransport()
    runtime.transport.current = transport
    runtime.transport.status.update({"transport": "serial", "state": "STREAMING", "sessionGeneration": 0})

    runtime.request_measurement_mode_api("VOLT")
    assert transport.commands == ["MODE=VOLT"]
    assert runtime.commands.appliedMode == "CAP"
    assert runtime.commands.transitionState == "requested"

    _dispatch_log(runtime, "MACK,id=42,old=CAP,new=VOLT,state=accepted")
    assert runtime.commands.appliedMode == "CAP"
    assert runtime.commands.pendingMode == "VOLT"

    _dispatch_log(runtime, "MAPP,id=99,gen=7,old=CAP,new=VOLT,seq=8,state=applied,transitionUs=500")
    assert runtime.commands.appliedMode == "CAP"
    _dispatch_log(runtime, "MAPP,id=42,gen=7,old=CAP,new=VOLT,seq=8,state=applied,transitionUs=500")
    assert runtime.commands.appliedMode == "VOLT"
    assert runtime.matrixStore.appliedMode == "VOLT"
    assert runtime.matrixStore.snapshot().seq is None


def test_legacy_rail_fields_on_mode_request_are_ignored_by_production_flow() -> None:
    runtime = BackendRuntime(AppConfiguration())
    transport = _CommandTransport()
    runtime.transport.current = transport
    runtime.transport.status.update({"transport": "serial", "state": "STREAMING", "sessionGeneration": 0})
    runtime.commands.railConfigured = True
    runtime.commands.railState = "applied"
    runtime.commands.measuredAvddV = 3.391
    runtime.commands.measuredAvssV = -2.5

    runtime.request_measurement_mode_api("VOLT", measured_avdd_v=3.45, measured_avss_v=-2.45)
    assert transport.commands == ["MODE=VOLT"]
    assert runtime.commands.transitionState == "requested"
    assert runtime.commands.measuredAvddV == pytest.approx(3.391)
    assert runtime.commands.measuredAvssV == pytest.approx(-2.5)


def test_explicit_debug_rail_configuration_remains_available() -> None:
    runtime = BackendRuntime(AppConfiguration())
    transport = _CommandTransport()
    runtime.transport.current = transport
    runtime.transport.status.update({"transport": "serial", "state": "STREAMING", "sessionGeneration": 0})
    runtime.commands.railConfigured = True
    runtime.commands.railState = "applied"
    runtime.commands.measuredAvddV = 3.391
    runtime.commands.measuredAvssV = -2.5

    runtime.configure_voltage_rail(3.45, -2.45)
    assert transport.commands == ["RAILCFG=3450000,-2450000"]
    assert runtime.commands.railState == "requested"


def test_rail_apply_timeout_marks_unknown_and_freezes_transition_until_resync() -> None:
    service = CommandService()
    service.request_rail(3_391_000, -2_500_000, lambda _command: None, desired_mode="VOLT")
    service.handle(
        _command_event(
            "rail",
            "accepted",
            51,
            requested={"avddUv": 3_391_000, "avssUv": -2_500_000, "source": "external"},
        )
    )
    service.timeout_old(seconds=-1.0)
    assert service.railState == "outcome_unknown"
    assert service.transitionState == "outcome_unknown"
    assert service.pendingMode == "VOLT"
    assert service.desiredModeAfterRail == "VOLT"
    assert "RAPP" in service.modeError


def test_second_accepted_id_cannot_hijack_active_rows_rail_or_ads_transaction() -> None:
    service = CommandService()
    service.request_rows(2, lambda _command: None)
    service.handle(_command_event("rows", "accepted", 4, requested=2))
    service.handle(_command_event("rows", "accepted", 5, requested=2))
    assert service.rowsRequestId == 4

    service.request_rail(3_391_000, -2_500_000, lambda _command: None)
    rail_value = {"avddUv": 3_391_000, "avssUv": -2_500_000, "source": "external"}
    service.handle(_command_event("rail", "accepted", 51, requested=rail_value))
    service.handle(_command_event("rail", "accepted", 52, requested=rail_value))
    assert service.railRequestId == 51

    service.handle(_command_event("ads_check", "accepted", 7, requested=100))
    service.handle(_command_event("ads_check", "accepted", 8, requested=100))
    assert service.adsDiagnostics["requestId"] == 7


def test_rows_and_ads_check_ignore_nonmatching_request_ids() -> None:
    service = CommandService()
    service.request_rows(2, lambda _command: None)
    service.handle(_command_event("rows", "accepted", 4, requested=2))
    service.handle(_command_event("rows", "applied", 5, applied=2, seq=9))
    assert service.activeRows == 8
    assert service.pendingRows == 2
    service.handle(_command_event("rows", "applied", 4, applied=2, seq=10))
    assert service.activeRows == 2
    assert service.pendingRows is None

    service.record_action("ads_check", "ADSCHK=100", 100, lambda _command: None)
    service.handle(_command_event("ads_check", "accepted", 7, requested=100))
    service.handle(
        _command_event(
            "ads_check", "complete", 8, raw_fields={"fresh": "100", "restore": "ok"}
        )
    )
    assert service.adsDiagnostics["state"] == "checking"
    assert service.adsDiagnostics["statistics"] == {}
    service.handle(
        _command_event(
            "ads_check", "complete", 7, raw_fields={"fresh": "100", "restore": "ok"}
        )
    )
    assert service.adsDiagnostics["state"] == "completed"
    assert service.adsDiagnostics["statistics"]["fresh"] == "100"


def test_rail_monitor_unavailable_chains_railcfg_before_volt_when_external_rails_supplied() -> None:
    runtime = BackendRuntime(AppConfiguration())
    transport = _CommandTransport()
    runtime.transport.current = transport
    runtime.transport.status.update({"transport": "serial", "state": "STREAMING", "sessionGeneration": 0})
    _dispatch_log(
        runtime,
        "PROTO,version=2,wires=ascii,ctrlMax=512,dataMax=2304,channels=CTRL/DATA/LOG/LIFECYCLE,"
        "caps=config_identity_v1/config_query_v1,legacyGen=tag_domain,railMonitor=unavailable,adcCrc=crc8",
    )

    runtime.request_measurement_mode_api("VOLT", measured_avdd_v=3.3, measured_avss_v=-1.8)
    assert transport.commands == ["RAILCFG=3300000,-1800000"]
    assert runtime.commands.transitionState == "configuring_rail"
    assert runtime.commands.pendingMode == "VOLT"

    _dispatch_log(runtime, "RACK,id=51,avdd=3300000,avss=-1800000,source=external,state=accepted")
    _dispatch_log(runtime, "RAPP,id=51,gen=2,seq=8,avdd=3300000,avss=-1800000,source=external,state=applied")
    assert transport.commands == ["RAILCFG=3300000,-1800000", "MODE=VOLT"]
    assert runtime.commands.railConfigured is True
    assert runtime.commands.transitionState == "requested"

    _dispatch_log(runtime, "MACK,id=52,old=CAP,new=VOLT,state=accepted")
    _dispatch_log(runtime, "MAPP,id=52,gen=3,old=CAP,new=VOLT,seq=9,state=applied,transitionUs=400")
    assert runtime.commands.appliedMode == "VOLT"
    assert runtime.commands.transitionState == "applied"


def test_rail_monitor_unavailable_rejects_cold_volt_without_measured_rail() -> None:
    runtime = BackendRuntime(AppConfiguration())
    transport = _CommandTransport()
    runtime.transport.current = transport
    runtime.transport.status.update({"transport": "serial", "state": "STREAMING", "sessionGeneration": 0})
    _dispatch_log(
        runtime,
        "PROTO,version=2,wires=ascii,ctrlMax=512,dataMax=2304,channels=CTRL/DATA/LOG/LIFECYCLE,"
        "caps=config_identity_v1/config_query_v1,legacyGen=tag_domain,railMonitor=unavailable,adcCrc=crc8",
    )

    with pytest.raises(ValueError, match="current-boot rail calibration"):
        runtime.request_measurement_mode_api("VOLT")
    assert transport.commands == []
    with pytest.raises(ValueError, match="current-boot rail calibration"):
        runtime.request_row_modes_api(["VOLT"] * 8)
    assert transport.commands == []


def test_rail_monitor_unavailable_chains_railcfg_before_row_modes_with_volt() -> None:
    runtime = BackendRuntime(AppConfiguration())
    transport = _CommandTransport()
    runtime.transport.current = transport
    runtime.transport.status.update({"transport": "serial", "state": "STREAMING", "sessionGeneration": 0})
    _dispatch_log(
        runtime,
        "PROTO,version=2,wires=ascii,ctrlMax=512,dataMax=2304,channels=CTRL/DATA/LOG/LIFECYCLE,"
        "caps=config_identity_v1/config_query_v1,legacyGen=tag_domain,railMonitor=unavailable,adcCrc=crc8",
    )

    target_modes = ["CAP", "CAP", "CAP", "CAP", "VOLT", "VOLT", "VOLT", "VOLT"]
    runtime.request_row_modes_api(target_modes, measured_avdd_v=3.3, measured_avss_v=-1.8)
    assert transport.commands == ["RAILCFG=3300000,-1800000"]
    assert runtime.commands.rowModeTransitionState == "configuring_rail"

    _dispatch_log(runtime, "RACK,id=61,avdd=3300000,avss=-1800000,source=external,state=accepted")
    _dispatch_log(runtime, "RAPP,id=61,gen=2,seq=10,avdd=3300000,avss=-1800000,source=external,state=applied")
    assert transport.commands == ["RAILCFG=3300000,-1800000", "ROWMODES=CCCCVVVV"]
    assert runtime.commands.rowModeTransitionState == "requested"


def test_external_rail_source_is_preserved_across_arl_and_measurement_frames() -> None:
    runtime = BackendRuntime(AppConfiguration())
    frame = _measurement_fixture("volt_rows2_mixed.txt")
    boot_id = int(frame.bootId or 12)
    runtime.commands.observe_boot(boot_id)
    runtime.telemetry.observe_boot(boot_id)
    _dispatch_log(
        runtime,
        "ARL,src=external,raw=0,mon=0,rail=5100000,avdd=3300000,avss=-1800000,"
        "exp=5100000,err=0,rv=1,rs=ok,age=5,split=external_measured",
    )
    assert runtime.commands.railConfigured is True
    assert runtime.commands.measuredAvddV == pytest.approx(3.3)
    assert runtime.commands.measuredAvssV == pytest.approx(-1.8)

    runtime._handle_event(
        replace(
            frame,
            bootId=boot_id,
            avddUv=3_300_000,
            avssUv=-1_800_000,
            railValid=True,
            railAgeFrames=25,
        )
    )
    assert runtime.telemetry.railTelemetry is not None
    assert runtime.telemetry.railTelemetry.source == "external"


def test_nonisolated_rail_requires_exact_firmware_session_even_if_boot_number_repeats():
    from sensorarray_app.domain.config_identity import FirmwareConfigIdentity
    from sensorarray_app.domain.status_models import RailTelemetry
    runtime = BackendRuntime(AppConfiguration())
    runtime.deviceInfo["protocol"] = {"railMonitorCapability": "unavailable"}
    runtime.commands.arbiter.state.currentAuthority = FirmwareConfigIdentity(
        sessionId="NEW", bootId=1, revision=3, appliedFrameBoundary=12,
        modeGeneration=1, modeRequestId=1, rowsGeneration=1, rowsRequestId=1,
        profileGeneration=1, profileRequestId=1, state="RESISTANCE", mode="RES",
        rows=1, profile=("RES",) * 8)
    rail = RailTelemetry(railSpanUv=5_100_000, valid=True, fresh=True, age=0, ageMs=0,
        source="internal_monitor", reason="ok", timestamp=1.0, avddUv=3_300_000,
        avssUv=-1_800_000, bootId=1, firmwareSession="OLD")
    runtime.telemetry.update_rail(rail)
    assert not runtime._has_current_boot_measured_rail()
    runtime.telemetry.update_rail(replace(rail, firmwareSession="NEW"))
    assert runtime._has_current_boot_measured_rail()
    runtime.telemetry.update_rail(replace(rail, firmwareSession="NEW", valid=False))
    assert not runtime._has_current_boot_measured_rail()
