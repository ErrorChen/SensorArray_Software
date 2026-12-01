from __future__ import annotations

import time
from pathlib import Path

import numpy as np
import pytest

from sensorarray_app.app.configuration import AppConfiguration
from sensorarray_app.domain.models import (
    CapacitanceFrame,
)
from sensorarray_app.protocol.registry import ProtocolRegistry
from sensorarray_app.store.matrix_store import MatrixStore
from sensorarray_backend.core.runtime import BackendRuntime
from sensorarray_backend.core.session_data import (
    SessionFrame,
    frames_to_measurement_ascii_bytes,
    load_session_frames,
)
from sensorarray_backend.core.snapshot import snapshot_payload

from tests.python.measurement_test_helpers import (
    FIXTURES,
    _envelope,
    _measurement_fixture,
)


@pytest.mark.parametrize("fixture_name", ["volt_rows2_mixed.txt", "res_rows1_mixed.txt"])
@pytest.mark.parametrize("fmt", ["csv", "xlsx", "mat", "h5", "zip"])
def test_voltage_and_resistance_export_import_round_trip(
    tmp_path: Path,
    fixture_name: str,
    fmt: str,
) -> None:
    source_runtime = BackendRuntime(AppConfiguration())
    frame = _measurement_fixture(fixture_name)
    source_runtime._handle_event(frame)
    data, _content_type, extension = source_runtime.export_session_file(fmt)
    path = tmp_path / f"{frame.mode.lower()}.{extension}"
    path.write_bytes(data)

    loaded = load_session_frames(path)
    restored = loaded[-1]
    assert restored.mode == frame.mode
    assert restored.unit == frame.unit
    assert restored.scale == frame.scale
    assert restored.source == frame.sourceTransport
    assert restored.generation == frame.generation
    assert restored.requestId == frame.requestId
    np.testing.assert_allclose(
        restored.physical_values()[: frame.cells], frame.physicalValues, equal_nan=True
    )
    np.testing.assert_allclose(
        restored.raw_fixed_values()[: frame.cells], frame.rawFixedValues, equal_nan=True
    )
    np.testing.assert_array_equal(restored.valid[: frame.cells], frame.validMask)
    np.testing.assert_array_equal(restored.fresh_values()[: frame.cells], frame.freshMask)
    expected_error_codes = np.where(
        frame.errorMask, frame.errorCodes.astype(np.int16), -1
    )
    np.testing.assert_array_equal(
        restored.error_code_values()[: frame.cells], expected_error_codes
    )
    np.testing.assert_array_equal(restored.pga_values()[: frame.cells], frame.pgaValues)

    imported_runtime = BackendRuntime(AppConfiguration())
    imported_runtime.commands.request_mode("RES", lambda _command: None)
    assert imported_runtime.commands.pendingMode == "RES"
    result = imported_runtime.import_session_file(str(path))
    snapshot = snapshot_payload(imported_runtime)
    assert result["measurementMode"] == frame.mode
    assert snapshot["measurement"]["appliedMode"] == frame.mode
    assert snapshot["matrix"]["mode"] == frame.mode
    assert snapshot["matrix"]["values"][0][0] == pytest.approx(float(frame.physicalValues[0]))
    assert snapshot["matrix"]["pga"][0][0] == int(frame.pgaValues[0])
    assert snapshot["measurement"]["pendingMode"] is None
    assert snapshot["measurement"]["transitionState"] == "resync_confirmed"


def test_replay_transport_registry_store_chain_uses_current_voltage_fixture() -> None:
    runtime = BackendRuntime(AppConfiguration())
    runtime.start()
    try:
        runtime.open_replay(str(FIXTURES / "volt_rows2_mixed.txt"), speed=100.0)
        runtime.start_replay()
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and runtime.matrixStore.snapshot().seq != 8:
            time.sleep(0.01)
        snapshot = snapshot_payload(runtime)
        assert snapshot["matrix"]["mode"] == "VOLT"
        assert snapshot["matrix"]["values"][0][0] == pytest.approx(-0.00125)
        assert snapshot["matrix"]["errorCodes"][0][4] == 0x03
        assert snapshot["matrix"]["pgaBypass"][0][6] is True
    finally:
        runtime.stop()


def test_replay_exported_mode_change_uses_synthetic_mack_mapp_boundary(tmp_path: Path) -> None:
    cap_values = np.full(64, np.nan)
    cap_values[:8] = 10.0
    cap_valid = np.zeros(64, dtype=bool)
    cap_valid[:8] = True
    cap_frame = SessionFrame(
        seq=7,
        timeSeconds=0.007,
        rows=1,
        valuesPf=cap_values,
        valid=cap_valid,
        measurementMode="CAP",
        physicalValues=cap_values,
        fresh=cap_valid,
        generation=3,
        requestId=4,
        source="replay",
    )
    voltage = _measurement_fixture("volt_rows2_mixed.txt")
    volt_values = np.full(64, np.nan)
    volt_values[: voltage.cells] = voltage.physicalValues
    volt_valid = np.zeros(64, dtype=bool)
    volt_valid[: voltage.cells] = voltage.validMask
    volt_fresh = np.zeros(64, dtype=bool)
    volt_fresh[: voltage.cells] = voltage.freshMask
    volt_raw = np.full(64, np.nan)
    volt_raw[: voltage.cells] = voltage.rawFixedValues
    volt_errors = np.full(64, -1, dtype=np.int16)
    volt_errors[: voltage.cells] = np.where(
        voltage.errorMask, voltage.errorCodes.astype(np.int16), -1
    )
    volt_pga = np.full(64, -1, dtype=np.int16)
    volt_pga[: voltage.cells] = voltage.pgaValues
    volt_frame = SessionFrame(
        seq=voltage.seq,
        timeSeconds=voltage.timestampUs / 1_000_000.0,
        rows=voltage.rows,
        valuesPf=np.full(64, np.nan),
        valid=volt_valid,
        measurementMode="VOLT",
        unit="V",
        scale=-6,
        physicalValues=volt_values,
        rawFixed=volt_raw,
        fresh=volt_fresh,
        errorCodes=volt_errors,
        pga=volt_pga,
        generation=voltage.generation,
        requestId=voltage.requestId,
        source="replay",
    )
    replay_path = tmp_path / "cap_to_volt.txt"
    replay_bytes = frames_to_measurement_ascii_bytes([cap_frame, volt_frame])
    assert b"MACK,id=42,old=CAP,new=VOLT,state=accepted\n" in replay_bytes
    assert b"MAPP,id=42,gen=7,old=CAP,new=VOLT,seq=8,state=applied" in replay_bytes
    replay_path.write_bytes(replay_bytes)

    runtime = BackendRuntime(AppConfiguration())
    runtime.start()
    try:
        runtime.open_replay(str(replay_path), speed=100.0)
        runtime.start_replay()
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and runtime.matrixStore.snapshot().mode != "VOLT":
            time.sleep(0.01)
        snapshot = snapshot_payload(runtime)
        assert snapshot["measurement"]["appliedMode"] == "VOLT"
        assert snapshot["measurement"]["requestId"] == 42
        assert snapshot["matrix"]["mode"] == "VOLT"
        assert snapshot["matrix"]["values"][0][0] == pytest.approx(-0.00125)
        history_modes = runtime.matrixStore.history.modes[
            runtime.matrixStore.history.ordered_indices()
        ].tolist()
        assert history_modes == ["CAP", "VOLT"]
    finally:
        runtime.stop()


def test_cap_session_rebuild_keeps_freshness_independent_from_invalid_cell() -> None:
    values = np.full(64, np.nan)
    values[:8] = np.arange(8, dtype=np.float64)
    valid = np.zeros(64, dtype=bool)
    valid[:8] = True
    valid[2] = False
    fresh = np.zeros(64, dtype=bool)
    fresh[:8] = True
    frame = SessionFrame(
        seq=5,
        timeSeconds=0.005,
        rows=1,
        valuesPf=values,
        valid=valid,
        measurementMode="CAP",
        physicalValues=values,
        fresh=fresh,
        expected=np.arange(64) < 8,
        acquired=np.arange(64) < 8,
        generation=99,
        requestId=88,
    )
    events = ProtocolRegistry().feed(_envelope(frames_to_measurement_ascii_bytes([frame])))
    parsed = [event for event in events if isinstance(event, CapacitanceFrame)]
    assert len(parsed) == 1
    assert parsed[0].rowFreshMask == 0x01
    assert parsed[0].primaryFreshMask == 0x01
    assert parsed[0].secondaryFreshMask == 0x01
    assert not parsed[0].validMask[2]


def test_cap_session_rebuild_preserves_primary_stale_secondary_fresh() -> None:
    values = np.full(64, np.nan)
    values[:8] = np.arange(8, dtype=np.float64)
    valid = np.zeros(64, dtype=bool)
    valid[:8] = True
    fresh = np.zeros(64, dtype=bool)
    fresh[4:8] = True
    frame = SessionFrame(
        seq=6,
        timeSeconds=0.006,
        rows=1,
        valuesPf=values,
        valid=valid,
        measurementMode="CAP",
        physicalValues=values,
        fresh=fresh,
        expected=np.arange(64) < 8,
        acquired=np.arange(64) < 8,
        generation=5,
        requestId=6,
    )
    payload = frames_to_measurement_ascii_bytes([frame])
    assert b"rf=01,pf=00,sf=01" in payload
    events = ProtocolRegistry().feed(_envelope(payload))
    parsed = [event for event in events if isinstance(event, CapacitanceFrame)]
    assert len(parsed) == 1
    assert parsed[0].rowFreshMask == 0x01
    assert parsed[0].primaryFreshMask == 0x00
    assert parsed[0].secondaryFreshMask == 0x01

    store = MatrixStore()
    assert store.add_capacitance(parsed[0])
    snapshot = store.snapshot()
    assert snapshot.fresh[0, :4].tolist() == [False] * 4
    assert snapshot.fresh[0, 4:].tolist() == [True] * 4


def test_static_imports_replace_history_and_leave_live_epoch_clean(tmp_path):
    source = BackendRuntime(AppConfiguration())
    source._handle_event(_measurement_fixture("volt_rows2_mixed.txt"))
    data, _, _ = source.export_session_file("zip")
    path = tmp_path / "one.zip"
    path.write_bytes(data)
    replayer = BackendRuntime(AppConfiguration())
    replayer.import_session_file(str(path))
    assert len(replayer.export_session_payload()["historyFrames"]) == 1
    replayer.import_session_file(str(path))
    assert len(replayer.export_session_payload()["historyFrames"]) == 1
    replayer._leave_imported_session()
    assert len(replayer.matrixStore.history.ordered_indices()) == 0
    assert not replayer.displayOperationEvents
