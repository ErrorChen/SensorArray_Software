from __future__ import annotations

import queue
import threading
import time
from dataclasses import replace

import pytest

from sensorarray_app.app.configuration import AppConfiguration
from sensorarray_app.domain.models import (
    ParserErrorEvent,
    TransportStateEvent,
)
from sensorarray_app.transport.manager import TransportManager
from sensorarray_backend.core.runtime import BackendRuntime
from sensorarray_backend.core.snapshot import snapshot_payload

from tests.python.measurement_test_helpers import (
    FIXTURES,
    _dispatch_log,
    _envelope,
    _measurement_fixture,
)


def test_snapshot_is_quantity_typed_and_excludes_invalid_stale_cells_from_display_range() -> None:
    runtime = BackendRuntime(AppConfiguration())
    runtime.ui.userOffsetsPf[0][0] = 999.0
    runtime.commands.bootId = 12
    runtime.telemetry.observe_boot(12)
    frame = _measurement_fixture("volt_rows2_mixed.txt")
    runtime._handle_event(frame)
    payload = snapshot_payload(runtime)

    assert payload["connection"]["transportMode"] == "serial"
    assert payload["measurement"]["appliedMode"] == "VOLT"
    assert payload["matrix"]["quantity"] == "voltage"
    assert payload["matrix"]["wireUnit"] == "V"
    assert payload["matrix"]["scale"] == -6
    assert payload["matrix"]["rawFixed"][0][0] == -1250.0
    assert payload["matrix"]["values"][0][0] == pytest.approx(-0.00125)
    # Raw scientific values stay ground referenced; the recommended heatmap
    # view is derived VSS-relative from this frame's same-boot rail.
    assert payload["matrix"]["displayValues"][0][0] == pytest.approx(2.49875)
    assert payload["display"]["voltageReference"] == "vss_relative"
    assert payload["voltage"]["groundV"][0][0] == pytest.approx(-0.00125)
    assert payload["voltage"]["vssRelativeV"][0][0] == pytest.approx(2.49875)
    assert payload["matrix"]["values"][0][4] is None
    assert payload["matrix"]["errorCodes"][0][4] == 0x03
    assert payload["matrix"]["errorReasons"][0][4] == "ADS DRDY timeout"
    assert payload["matrix"]["pga"][0][:7] == [1, 2, 4, 8, 16, 32, 0]
    assert payload["matrix"]["pgaBypass"][0][6] is True
    assert payload["matrix"]["fresh"][1][1] is False
    assert payload["capacitance"]["available"] is False
    assert payload["display"]["colorRange"]["min"] != 999.0

    runtime.capture_baseline()
    assert runtime.ui.baseline is None
    assert runtime.ui.baselineInvalidReason == "Available when an active row uses CAP"
    with pytest.raises(ValueError, match="active row uses CAP"):
        runtime.set_display_mode("delta_percent")


def test_voltage_reference_selector_never_uses_missing_or_old_boot_rail() -> None:
    runtime = BackendRuntime(AppConfiguration())
    runtime.commands.bootId = 22
    runtime.telemetry.observe_boot(22)
    runtime._handle_event(_measurement_fixture("volt_rows2_mixed.txt"))

    runtime.update_display_settings({"voltageReference": "rail_normalized"})
    normalized = snapshot_payload(runtime)
    assert normalized["matrix"]["unit"] == "%"
    assert normalized["matrix"]["displayValues"][0][0] == pytest.approx((2.49875 / 5.891) * 100.0)

    runtime.update_display_settings({"voltageReference": "ground"})
    ground = snapshot_payload(runtime)
    assert ground["matrix"]["displayValues"][0][0] == pytest.approx(-0.00125)

    runtime.telemetry.railTelemetry = replace(runtime.telemetry.railTelemetry, bootId=21)
    runtime.update_display_settings({"voltageReference": "vss_relative"})
    old_boot = snapshot_payload(runtime)
    assert old_boot["voltage"]["derivedValid"] is False
    assert old_boot["matrix"]["displayValues"][0][0] is None

    with pytest.raises(ValueError, match="voltageReference"):
        runtime.update_display_settings({"voltageReference": "nominal"})


def test_crc_bad_frame_never_updates_store_and_next_frame_recovers() -> None:
    runtime = BackendRuntime(AppConfiguration())
    good = (FIXTURES / "volt_rows2_mixed.txt").read_bytes()
    bad = good.replace(b"D0,-1250", b"D0,-1251", 1)

    bad_events = runtime.registry.feed(_envelope(bad))
    assert any(isinstance(event, ParserErrorEvent) and event.reason == "crc" for event in bad_events)
    for event in bad_events:
        runtime._handle_event(event)
    assert runtime.matrixStore.snapshot().seq is None
    assert runtime.stats.crcFailures == 1

    for event in runtime.registry.feed(_envelope(good)):
        runtime._handle_event(event)
    snapshot = runtime.matrixStore.snapshot()
    assert snapshot.mode == "VOLT"
    assert snapshot.seq == 8
    assert snapshot.matrix[0, 0] == pytest.approx(-0.00125)


def test_runtime_drops_envelope_from_previous_transport_generation() -> None:
    runtime = BackendRuntime(AppConfiguration())
    runtime.commands.reset_session(2)
    runtime.transport.status.update({"sessionGeneration": 2, "transport": "replay"})
    runtime.start()
    try:
        packet = (FIXTURES / "volt_rows2_mixed.txt").read_bytes()
        runtime.inputQueue.put(_envelope(packet, session_generation=1))
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            if runtime.stats.snapshot(0.0)["parserRejects"]:
                break
            time.sleep(0.01)
        assert runtime.matrixStore.snapshot().seq is None

        runtime.inputQueue.put(_envelope(packet, session_generation=2))
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and runtime.matrixStore.snapshot().seq != 8:
            time.sleep(0.01)
        assert runtime.matrixStore.snapshot().seq == 8
    finally:
        runtime.stop()


def test_new_transport_session_clears_battery_ads_and_rate_fallbacks() -> None:
    runtime = BackendRuntime(AppConfiguration())
    _dispatch_log(runtime, "ABAT,bt=4012,valid=1,fresh=1,ageMs=1,rail=5200000,railState=ok,reason=ok")
    _dispatch_log(runtime, "ADS,chip=1262,valid=1")
    _dispatch_log(runtime, "SF50,cfps=200.0,efps=50.0,ofps=5.0/50.0/50.0")
    assert snapshot_payload(runtime)["battery"]["batteryMv"] == 4012
    assert snapshot_payload(runtime)["ads"]["identityConfirmed"] is True
    assert snapshot_payload(runtime)["ads"]["chip"] == "1262"

    runtime.transport.status.update({"sessionGeneration": 1, "transport": "serial"})
    runtime.start()
    try:
        runtime.inputQueue.put(TransportStateEvent("serial", "STREAMING", 1, "new device"))
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and runtime.commands.sessionGeneration != 1:
            time.sleep(0.01)
        snapshot = snapshot_payload(runtime)
        assert snapshot["battery"]["batteryText"] == "N/A"
        assert snapshot["battery"]["available"] is False
        assert snapshot["ads"]["identityAvailable"] is False
        assert snapshot["ads"]["identityConfirmed"] is None
        assert snapshot["ads"]["chip"] == "unknown"
        assert snapshot["rates"]["captureFps"] is None
        assert snapshot["rates"]["emittedFps"] is None
    finally:
        runtime.stop()


def test_runtime_routes_typed_sf50_window_into_sequence_loss_reconciliation() -> None:
    runtime = BackendRuntime(AppConfiguration())
    runtime.commands.bootId = 12
    runtime.stats.record_frame(seq=101, source="replay", boot_id=12)
    runtime.stats.record_frame(seq=105, source="replay", boot_id=12)
    assert runtime.stats.unknownSequenceGap == 3

    _dispatch_log(
        runtime,
        "SF50,seq=101-110,n=10,cfps=10.0,efps=8.0,"
        "ofps=0.0/8.0/0.0,bad=2/0/2,drop=0/0/0,q=0/1",
    )
    diagnostics = runtime.stats.snapshot(0.0)
    assert diagnostics["firmwareSuppressedNonFresh"] == 2
    assert diagnostics["hostUnexplainedSequenceGap"] == 1
    assert runtime.deviceInfo["performance"]["SF50"]["invalidFrames"] == 2


def test_runtime_uses_ble_data_drop_counter_as_attach_relative_sequence_evidence() -> None:
    runtime = BackendRuntime(AppConfiguration())
    runtime.commands.bootId = 13
    runtime.transport.status.update({"transport": "ble", "connectionGeneration": 3})
    runtime.stats.record_frame(seq=1, source="ble", boot_id=13, connection_generation=3)

    _dispatch_log(runtime, "BL50,conn=1,sub=111,dropD=10,dropL=2,dropC=0", source="ble")
    assert runtime.stats.firmwareAttributedSequenceGap == 0
    runtime.stats.record_frame(seq=4, source="ble", boot_id=13, connection_generation=3)
    assert runtime.stats.unknownSequenceGap == 2

    _dispatch_log(runtime, "BL50,conn=1,sub=111,dropD=12,dropL=2,dropC=0", source="ble")
    assert runtime.stats.firmwareAttributedSequenceGap == 2
    assert runtime.stats.unknownSequenceGap == 0


def test_backend_snapshot_waits_for_atomic_parser_state_batch() -> None:
    runtime = BackendRuntime(AppConfiguration())
    entered = threading.Event()
    completed = threading.Event()

    def capture() -> None:
        entered.set()
        snapshot_payload(runtime)
        completed.set()

    runtime._lock.acquire()
    worker = threading.Thread(target=capture, daemon=True)
    try:
        worker.start()
        assert entered.wait(1.0)
        assert not completed.wait(0.05)
    finally:
        runtime._lock.release()
    assert completed.wait(1.0)


def test_transport_state_information_is_not_reported_as_an_error() -> None:
    manager = TransportManager(queue.Queue())
    manager.status["sessionGeneration"] = 3
    manager.status["deviceIdentity"] = {"transport": "serial", "serialNumber": "old"}

    manager.apply_state_event(TransportStateEvent("replay", "STREAMING", 3, r"C:\fixtures\cap.replay"))
    assert manager.status["message"] == r"C:\fixtures\cap.replay"
    assert manager.status["error"] == ""

    manager.apply_state_event(TransportStateEvent("replay", "ERROR", 3, "fixture CRC failure"))
    assert manager.status["error"] == "fixture CRC failure"
    manager.disconnect()
    assert manager.status["state"] == "DISCONNECTED"
    assert manager.status["device"] == ""
    assert manager.status["message"] == ""
    assert manager.status["error"] == ""
    assert manager.status["deviceIdentity"] is None


def test_setup_profiles_keep_v1_compatibility_and_v2_measurement_fields() -> None:
    runtime = BackendRuntime(AppConfiguration())
    result_v1 = runtime.apply_setup_profile({"schemaVersion": 1, "transport": {}, "display": {}})
    assert result_v1["ok"] is True
    assert runtime.preferredMeasurementMode == "CAP"
    assert runtime.measuredAvddV is None
    assert runtime.measuredAvssV is None

    result_v2 = runtime.apply_setup_profile(
        {
            "schemaVersion": 2,
            "transport": {},
            "display": {},
            "acquisition": {"measurementMode": "RES"},
            "voltageRail": {"measuredAvddV": 3.391, "measuredAvssV": -2.5},
        }
    )
    profile = result_v2["profile"]
    assert profile["acquisition"]["measurementMode"] == "RES"
    assert profile["voltageRail"] == {"measuredAvddV": 3.391, "measuredAvssV": -2.5}

    with pytest.raises(ValueError, match="CAP, VOLT, or RES"):
        runtime.apply_setup_profile(
            {"schemaVersion": 2, "acquisition": {"measurementMode": "TEMPERATURE"}}
        )
