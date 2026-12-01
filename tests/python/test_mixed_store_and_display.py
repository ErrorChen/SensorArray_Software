from __future__ import annotations

import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from sensorarray_app.app.configuration import AppConfiguration
from sensorarray_app.domain.models import (
    CapacitanceFrame,
    DisplayMode,
    MeasurementFrame,
    TransportEnvelope,
)
from sensorarray_app.protocol.registry import ProtocolRegistry
from sensorarray_app.store.history_store import MatrixHistoryStore
from sensorarray_app.store.matrix_store import MatrixStore
from sensorarray_backend.core.runtime import BackendRuntime
from sensorarray_backend.core.snapshot import _display_matrix, snapshot_payload

from tests.python.measurement_test_helpers import PROFILE, mixed_frame, row_measurement


def test_homogeneous_row_profile_rmapp_arms_all_legacy_frame_gates():
    fixture_root = Path(__file__).resolve().parents[1] / "fixtures" / "current_protocol"

    def parse_measurement(name: str):
        envelope = TransportEnvelope(
            source="replay",
            channel="data",
            deviceId="ROW_PROFILE_GATE",
            sessionGeneration=0,
            receivedMonotonicNs=time.monotonic_ns(),
            receivedWallTime=time.time(),
            rawPayload=(fixture_root / name).read_bytes(),
        )
        return next(event for event in ProtocolRegistry().feed(envelope) if isinstance(event, MeasurementFrame))

    voltage_frame = parse_measurement("volt_rows2_mixed.txt")
    resistance_frame = parse_measurement("res_rows1_mixed.txt")
    cap_frame = CapacitanceFrame(
        seq=20,
        timestampUs=20_000,
        rows=1,
        cells=8,
        generation=99,
        requestId=88,
        rowFreshMask=1,
        primaryFreshMask=1,
        secondaryFreshMask=1,
        badStaleCount=0,
        badMixedCount=0,
        badInvalidCount=0,
        rawFixedValues=np.full(8, 40_000_000, dtype=np.int64),
        rawPfValues=np.full(8, 40.0),
        correctedPfValues=np.full(8, 7.0),
        validMask=np.ones(8, dtype=bool),
        sourceTransport="replay",
        sessionGeneration=0,
        receivedTime=time.time(),
        receivedMonotonicNs=time.monotonic_ns(),
    )

    cases = (
        ("CAP", cap_frame, 20, 11, 62),
        ("VOLT", voltage_frame, voltage_frame.seq, voltage_frame.generation, voltage_frame.requestId),
        ("RES", resistance_frame, resistance_frame.seq, resistance_frame.generation, resistance_frame.requestId),
    )
    for mode, frame, boundary, generation, request_id in cases:
        store = MatrixStore()
        prior_mode = "RES" if mode != "RES" else "VOLT"
        store.apply_measurement_mode(prior_mode, 1, 1, 1)
        accepted_before = store.add_capacitance(frame) if mode == "CAP" else store.add_measurement(frame)
        assert accepted_before is False

        store.apply_row_modes((mode,) * 8, generation, request_id, boundary)
        accepted_after = store.add_capacitance(frame) if mode == "CAP" else store.add_measurement(frame)
        assert accepted_after is True
        assert store.snapshot().mode == mode


def test_heterogeneous_saved_profile_uses_mixed_even_when_active_prefix_is_cap():
    profile = ("CAP", "CAP", "CAP", "CAP", "RES", "VOLT", "VOLT", "RES")
    store = MatrixStore()
    store.apply_rows(4, generation=3, request_id=14, frame_seq=19)
    store.apply_row_modes(profile, generation=11, request_id=62, frame_seq=20)
    legacy_frame = CapacitanceFrame(
        seq=20,
        timestampUs=20_000,
        rows=4,
        cells=32,
        generation=3,
        requestId=14,
        rowFreshMask=0x0F,
        primaryFreshMask=0x0F,
        secondaryFreshMask=0x0F,
        badStaleCount=0,
        badMixedCount=0,
        badInvalidCount=0,
        rawFixedValues=np.full(32, 40_000_000, dtype=np.int64),
        rawPfValues=np.full(32, 40.0),
        correctedPfValues=np.full(32, 7.0),
        validMask=np.ones(32, dtype=bool),
        sourceTransport="replay",
        sessionGeneration=0,
        receivedTime=time.time(),
        receivedMonotonicNs=time.monotonic_ns(),
    )

    # Firmware 8045 decides its frame family from all eight persisted row
    # modes, while the actual M wire profile uses N for inactive S5..S8.
    assert store.add_capacitance(legacy_frame) is False
    frame = replace(
        mixed_frame(20, profile=profile),
        rows=4,
        cells=32,
        rowsGeneration=3,
        rowsRequestId=14,
        profile=("CAP", "CAP", "CAP", "CAP", "NONE", "NONE", "NONE", "NONE"),
        rowFrames=tuple(row_measurement(row, "CAP", 7.0) for row in range(1, 5)),
        expectedMask=np.ones(32, dtype=bool),
        acquiredMask=np.ones(32, dtype=bool),
    )
    assert store.add_mixed(frame) is True
    snapshot = store.snapshot()
    assert snapshot.layout == "MIXED"
    assert snapshot.mode == "MIXED"
    assert snapshot.activeRows == 4
    assert snapshot.rowModes == profile
    assert snapshot.profileGeneration == 11
    assert snapshot.profileRequestId == 62


def test_rows_rapp_does_not_replace_independent_measurement_mode_gate():
    fixture = Path(__file__).resolve().parents[1] / "fixtures" / "current_protocol" / "volt_rows2_mixed.txt"
    envelope = TransportEnvelope(
        source="replay",
        channel="data",
        deviceId="ROWS_GATE_INDEPENDENCE",
        sessionGeneration=0,
        receivedMonotonicNs=time.monotonic_ns(),
        receivedWallTime=time.time(),
        rawPayload=fixture.read_bytes(),
    )
    voltage_frame = next(
        event for event in ProtocolRegistry().feed(envelope)
        if isinstance(event, MeasurementFrame)
    )

    store = MatrixStore()
    store.apply_measurement_mode(
        "VOLT",
        generation=voltage_frame.generation,
        request_id=voltage_frame.requestId,
        frame_seq=voltage_frame.seq,
    )
    # A later ROWS transaction changes only geometry identity.  It must not
    # weaken or replace the already-applied MODE generation/request gate.
    store.apply_rows(2, generation=99, request_id=98, frame_seq=voltage_frame.seq + 1)

    current = replace(voltage_frame, seq=voltage_frame.seq + 2)
    assert store.add_measurement(current) is True
    stale_mode_generation = replace(
        voltage_frame,
        seq=voltage_frame.seq + 3,
        generation=voltage_frame.generation + 1,
    )
    assert store.add_measurement(stale_mode_generation) is False


def test_mixed_store_rejects_wrong_rows_geometry_generation_and_request_identity():
    store = MatrixStore()
    store.apply_rows(8, generation=2, request_id=3, frame_seq=100)
    store.apply_row_modes(PROFILE, generation=11, request_id=62, frame_seq=100)
    frame = mixed_frame(101)
    assert store.add_mixed(frame) is True

    store.apply_rows(5, generation=4, request_id=14, frame_seq=102)
    five_row_profile = ("RES", "VOLT", "VOLT", "CAP", "CAP", "VOLT", "VOLT", "RES")
    store.apply_row_modes(five_row_profile, generation=12, request_id=63, frame_seq=102)
    five_rows = replace(
        mixed_frame(102, profile=five_row_profile),
        rows=5,
        cells=40,
        rowsGeneration=4,
        rowsRequestId=14,
        profileGeneration=12,
        profileRequestId=63,
        profile=("RES", "VOLT", "VOLT", "CAP", "CAP", "NONE", "NONE", "NONE"),
        rowFrames=mixed_frame(102, profile=five_row_profile).rowFrames[:5],
        expectedMask=np.ones(40, dtype=bool),
        acquiredMask=np.ones(40, dtype=bool),
    )
    wrong_geometry = replace(
        five_rows,
        rows=4,
        cells=32,
        profile=("RES", "VOLT", "VOLT", "CAP", "NONE", "NONE", "NONE", "NONE"),
        rowFrames=five_rows.rowFrames[:4],
        expectedMask=np.ones(32, dtype=bool),
        acquiredMask=np.ones(32, dtype=bool),
    )
    assert store.add_mixed(wrong_geometry) is False
    assert store.add_mixed(replace(five_rows, rowsGeneration=5)) is False
    assert store.add_mixed(replace(five_rows, rowsRequestId=99)) is False
    assert store.add_mixed(five_rows) is True


def test_mixed_store_keeps_domain_caches_metadata_and_colour_ranges_isolated():
    runtime = BackendRuntime(AppConfiguration())
    runtime.matrixStore.apply_row_modes(PROFILE, 11, 62, 100)
    assert runtime.matrixStore.add_mixed(mixed_frame(101))
    matrix = runtime.matrixStore.snapshot()
    payload = snapshot_payload(runtime)

    assert matrix.layout == "MIXED"
    assert matrix.unit == ""
    assert matrix.quantity == "resistance"
    assert matrix.domain == "row_specific"
    assert matrix.rowModes == PROFILE
    assert matrix.rowUnits == ("ohm", "V", "V", "pF", "pF", "V", "V", "ohm")
    assert np.isnan(matrix.capValues[0]).all()
    assert np.allclose(matrix.capValues[3], 6.3)
    assert np.allclose(matrix.voltValues[1], 0.2)
    assert np.allclose(matrix.resValues[0], 10_001.0)
    assert payload["frame"]["layout"] == "MIXED"
    assert payload["frame"]["profileGeneration"] == 11
    assert payload["matrix"]["modeByRow"] == list(PROFILE)

    ranges = payload["display"]["colourRanges"]
    assert ranges["cap_absolute"]["max"] < 100.0
    assert ranges["resistance"]["max"] > 10_000.0
    assert ranges["voltage"]["min"] < 0 < ranges["voltage"]["max"]


@pytest.mark.parametrize("value", [10_025.0, 670.0])
def test_single_resistance_value_uses_positive_non_neutral_colour_position(value: float):
    runtime = BackendRuntime(AppConfiguration())
    minimum, maximum = runtime._colour_range_for_domain(
        "resistance",
        np.asarray([value]),
        np.asarray([True]),
    )
    normalized = (value - minimum) / (maximum - minimum)
    assert maximum > minimum
    assert normalized > 0.5


def test_signed_voltage_delta_and_active_row_colour_rules():
    runtime = BackendRuntime(AppConfiguration())
    assert runtime._colour_range_for_domain("voltage", np.asarray([0.25]), np.asarray([True])) == (-0.2625, 0.2625)
    assert runtime._colour_range_for_domain("cap_delta", np.asarray([-2.0]), np.asarray([True])) == (-2.1, 2.1)

    matrix = np.zeros((8, 8), dtype=np.float64)
    matrix[0, 0] = 10.0
    matrix[1, 0] = 1_000_000.0
    usable = np.ones((8, 8), dtype=bool)
    metadata = SimpleNamespace(activeRows=1, rowModes=("RES",) * 8)
    ranges = runtime.colour_ranges(metadata, matrix, usable)
    assert ranges["resistance"]["max"] < 100.0


def test_history_inserts_mode_discontinuity_for_same_cell():
    history = MatrixHistoryStore(10)
    for seq, mode, value in ((1, "CAP", 6.0), (2, "RES", 10_000.0), (3, "CAP", 6.3)):
        values = np.full(64, np.nan)
        valid = np.zeros(64, dtype=bool)
        values[0] = value
        valid[0] = True
        history.append(
            seq,
            float(seq),
            values,
            valid,
            1,
            mode="MIXED",
            row_modes=(mode,) * 8,
            row_units=(("pF" if mode == "CAP" else "ohm"),) * 8,
            row_scales=((-6 if mode == "CAP" else -3),) * 8,
        )
    result = history.slice([0], measurement_mode="CAP")
    assert result.seq.tolist() == [1, 2, 3]
    assert result.valid[:, 0].tolist() == [True, False, True]
    assert np.isnan(result.values[1, 0])


def test_mixed_baseline_and_delta_touch_only_cap_rows():
    runtime = BackendRuntime(AppConfiguration())
    # Keep this assertion focused on the CAP baseline transform.  The default
    # voltage view is VSS-relative and correctly becomes unavailable without
    # same-boot rail telemetry.
    runtime.ui.voltageReference = "ground"
    runtime.transport.status.update({"transport": "serial", "device": ""})
    runtime._handle_event(mixed_frame(1, cap_value=6.0))
    runtime.capture_baseline()
    assert runtime._baseline_session is not None
    runtime._baseline_session.minSamples = 1
    runtime._handle_event(mixed_frame(2, cap_value=6.3))
    baseline = runtime._baseline_session.complete()
    runtime.ui.baseline = baseline
    runtime.ui.displayMode = DisplayMode.DELTA_PERCENT
    runtime._baseline_session = None
    runtime._handle_event(mixed_frame(3, cap_value=6.93))
    matrix = runtime.matrixStore.snapshot()
    display = _display_matrix(runtime, matrix)

    assert not baseline.validMask[:24].any()
    assert baseline.validMask[24:40].all()
    assert not baseline.validMask[40:].any()
    assert display[3, 0] == pytest.approx(10.0)
    assert display[0, 0] == pytest.approx(10_001.0)
    assert display[1, 0] == pytest.approx(0.2)


def test_zero_current_offsets_in_mixed_frame_updates_only_active_cap_cells():
    runtime = BackendRuntime(AppConfiguration())
    runtime.matrixStore.apply_row_modes(PROFILE, 11, 62, 100)
    assert runtime.matrixStore.add_mixed(mixed_frame(101, cap_value=6.3))
    result = runtime.zero_current_offsets("all")
    offsets = np.asarray(result["offsetsPf"], dtype=np.float64)

    assert result["changedCells"] == 16
    assert np.allclose(offsets[3:5, :], 6.3)
    assert np.count_nonzero(offsets[:3, :]) == 0
    assert np.count_nonzero(offsets[5:, :]) == 0
    with pytest.raises(ValueError, match="not an active capacitance row"):
        runtime.zero_current_offsets("row", row=1)


def test_recorded_zero_clear_are_separate_timestamped_events_and_archive_roundtrips(tmp_path):
    import gzip
    import json
    from sensorarray_backend.core.session_data.recording_archive import write_recording_archive, archive_events, iter_recording_archive
    runtime = BackendRuntime(AppConfiguration())
    runtime.matrixStore.apply_row_modes(PROFILE, 11, 62, 100)
    first = mixed_frame(101, cap_value=6.3)
    assert runtime.matrixStore.add_mixed(first)
    recording = runtime.start_scientific_recording(str(tmp_path))["recording"]
    runtime._record_scientific_frame(first)
    runtime.zero_current_offsets("all")
    second = mixed_frame(102, cap_value=6.4)
    assert runtime.matrixStore.add_mixed(second)
    runtime._record_scientific_frame(second)
    runtime.clear_offsets("all")
    final = runtime.stop_scientific_recording()["recording"]
    assert final["receivedFrames"] == final["writtenFrames"] == 2
    assert final["writtenEvents"] >= 3 and final["droppedEvents"] == 0
    directory = Path(recording["directory"])
    with gzip.open(directory / "frames.jsonl.gz", "rt") as handle:
        raw = [json.loads(line) for line in handle]
    assert [row["seq"] for row in raw] == [101, 102]
    assert all("offsetsPf" not in row for row in raw)
    archive = tmp_path / "complete.zip"
    write_recording_archive(directory, archive)
    events = archive_events(archive)
    zero = next(event for event in events if event["kind"] == "OFFSET_ZERO")
    clear = next(event for event in events if event["kind"] == "OFFSET_CLEAR")
    assert zero["afterFrameSeq"] == 101 and zero["sampledFrameSeq"] == 101
    assert zero["offsetsPf"][3][0] == pytest.approx(6.3)
    assert clear["afterFrameSeq"] == 102 and clear["offsetsPf"][3][0] == 0
    assert zero["hostMonotonicNs"] < clear["hostMonotonicNs"]
    frames = list(iter_recording_archive(archive))
    assert [frame.seq for frame in frames] == [101, 102]
    assert frames[1].physical_values()[24] == pytest.approx(6.4)
    assert (frames[1].physical_values()[24] - zero["offsetsPf"][3][0]) == pytest.approx(0.1)
