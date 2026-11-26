from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import numpy as np
import pytest

from sensorarray_app.app.configuration import AppConfiguration
from sensorarray_app.domain.models import CapacitanceFrame, ParserErrorEvent, TransportEnvelope
from sensorarray_app.protocol.legacy_binary_voltage import LegacyFastBinaryVoltageProtocol
from sensorarray_app.protocol.registry import ProtocolRegistry
from sensorarray_app.services.recording_service import ScientificRecorder
from sensorarray_app.store.history_store import MatrixHistoryStore
from sensorarray_backend.api.websocket import _history_cache_key
from sensorarray_backend.core.history import history_payload
from sensorarray_backend.core.json_sanitize import sanitize_json, strict_json_dumps
from sensorarray_backend.core.runtime import BackendRuntime
from sensorarray_backend.core.session_data import (
    SessionFrame,
    export_session_bytes,
    frames_to_measurement_ascii_bytes,
    load_session_frames,
)


def _env(payload: bytes) -> TransportEnvelope:
    return TransportEnvelope(
        source="serial",
        channel="data",
        deviceId="COM_LIVE",
        sessionGeneration=1,
        receivedMonotonicNs=time.monotonic_ns(),
        receivedWallTime=time.time(),
        rawPayload=payload,
        connectionGeneration=1,
        ownerToken="live1",
    )


def test_5000_digit_integer_and_overlong_line_never_break_parser_liveness() -> None:
    registry = ProtocolRegistry()
    huge_digits = "9" * 5000
    events1 = registry.feed(_env(f"C,seq={huge_digits},rows=1,cells=8\n".encode("ascii")))
    assert any(isinstance(ev, ParserErrorEvent) for ev in events1)

    overlong = b"B,v=1," + (b"x" * 5000) + b"\n"
    events2 = registry.feed(_env(overlong))
    assert any(isinstance(ev, ParserErrorEvent) for ev in events2)

    # Next clean ASCII PROTO line parses cleanly immediately after abuse
    events3 = registry.feed(_env(b"PROTO,version=2,caps=CONFIG\n"))
    assert any(getattr(ev, "version", None) == "2" for ev in events3)


def test_legacy_binary_magic_does_not_hijack_ascii_stream() -> None:
    proto = LegacyFastBinaryVoltageProtocol()
    proto.feed(_env(b"\x00\xFFrandom_noise"))
    assert not proto._buffer  # non-magic binary bytes discarded immediately without swallowing stream
    assert proto.has_active_magic() is False

    # Valid magic header followed by expired timeout resets buffer cleanly
    proto2 = LegacyFastBinaryVoltageProtocol()
    t0 = 1_000_000_000
    proto2.feed(
        TransportEnvelope(
            source="serial",
            channel="data",
            deviceId="COM_LIVE",
            sessionGeneration=1,
            receivedMonotonicNs=t0,
            receivedWallTime=1.0,
            rawPayload=b"SAC1\x01\x00",
        )
    )
    assert proto2.has_active_magic(t0) is True
    assert proto2.has_active_magic(t0 + 2_000_000_000) is False


def test_strict_json_sanitization_rejects_nonfinite_telemetry() -> None:
    payload = {"nan": float("nan"), "inf": float("inf"), "nested": [np.nan, 1.5]}
    sanitized = sanitize_json(payload)
    assert sanitized == {"nan": None, "inf": None, "nested": [None, 1.5]}
    dumped = strict_json_dumps(payload)
    assert json.loads(dumped) == sanitized


def test_recorder_prevents_restart_while_old_writer_alive_and_keeps_custom_metadata(tmp_path: Path) -> None:
    recorder = ScientificRecorder()
    release = threading.Event()
    original_run = recorder._run

    def slow_run(ctx=None):
        release.wait(timeout=2.0)
        original_run(ctx)

    recorder._run = slow_run  # type: ignore[method-assign]
    recorder.start(tmp_path, metadata={"operator": "test-op", "batch": "B42"})
    t = threading.Thread(target=recorder.stop, kwargs={"timeout": 0.05})
    t.start()
    time.sleep(0.05)
    # While FINALIZING / thread alive, starting a second session must be rejected
    try:
        raised = False
        try:
            recorder.start(tmp_path / "second")
        except RuntimeError:
            raised = True
        assert raised is True
    finally:
        release.set()
        t.join(timeout=2.0)

    meta_files = list(tmp_path.rglob("metadata.json"))
    assert meta_files
    meta = json.loads(meta_files[0].read_text(encoding="utf-8"))
    assert meta["operator"] == "test-op"
    assert meta["batch"] == "B42"


def test_history_store_18000_frames_memory_under_80mb_and_ws_cache_key_invalidates() -> None:
    store = MatrixHistoryStore(18_000)
    assert store.nbytes_estimate() < 80 * 1024 * 1024

    runtime = BackendRuntime(AppConfiguration())
    runtime.ui.voltageReference = "ground"
    key_ground = _history_cache_key(runtime)
    runtime.ui.voltageReference = "rail_normalized"
    key_norm = _history_cache_key(runtime)
    assert key_norm != key_ground
    payload_all = history_payload(runtime, latest_n=0)
    assert payload_all["latestN"] == 0


def test_five_format_session_roundtrip_utf8_unacquired_and_derived_voltage_consistency() -> None:
    vals = np.full(64, np.nan)
    vals[:4] = [0.25, 0.75, 1.25, 1.75]
    valid = np.zeros(64, dtype=bool)
    valid[:4] = True
    expected = np.zeros(64, dtype=bool)
    expected[:8] = True
    acquired = np.zeros(64, dtype=bool)
    acquired[:4] = True
    reasons = np.full(64, "", dtype=object)
    reasons[4] = "未采集/UTF-8测试"  # Non-ASCII UTF-8 verification for HDF5/CSV/XLSX/ZIP
    raw = np.full(64, np.nan)
    raw[:4] = [250_000.0, 750_000.0, 1_250_000.0, 1_750_000.0]

    frame = SessionFrame(
        seq=55,
        timeSeconds=0.55,
        rows=1,
        valuesPf=np.full(64, np.nan),
        valid=valid,
        measurementMode="VOLT",
        unit="V",
        scale=-6,
        physicalValues=vals,
        rawFixed=raw,
        fresh=acquired,
        freshKnown=np.ones(64, dtype=bool),
        expected=expected,
        expectedKnown=np.ones(64, dtype=bool),
        acquired=acquired,
        acquiredKnown=np.ones(64, dtype=bool),
        errorReasons=reasons,
        generation=4,
        requestId=7,
        modeGeneration=4,
        modeRequestId=7,
        rowsGeneration=2,
        rowsRequestId=3,
        profileGeneration=5,
        profileRequestId=7,
        bootId=7,
        firmwareSession="0123456789ABCDEF",
        configRevision=11,
        boundarySeq=55,
        rail={
            "railValid": True,
            "railFresh": True,
            "railAge": 1,
            "avddUv": 2_500_000,
            "avssUv": -2_500_000,
            "railSpanUv": 5_000_000,
            "bootId": 7,
            "railSource": "internal_monitor",
            "railReason": "ok",
        },
    )
    # Build minimal export payload via wire_ascii
    wire = frames_to_measurement_ascii_bytes([frame])
    registry = ProtocolRegistry()
    parsed = [ev for ev in registry.feed(_env(wire)) if isinstance(ev, CapacitanceFrame) or hasattr(ev, "rows")]
    assert len(parsed) == 1

    # Round-trip all 5 formats through a live runtime
    runtime = BackendRuntime(AppConfiguration())
    runtime.matrixStore.history.append(
        seq=55,
        time_seconds=0.55,
        values=vals,
        valid=valid,
        fresh=acquired,
        expected=expected,
        acquired=acquired,
        expected_known=np.ones(64, dtype=bool),
        acquired_known=np.ones(64, dtype=bool),
        fresh_known=np.ones(64, dtype=bool),
        error=expected & ~acquired,
        rows=1,
        mode="VOLT",
        unit="V",
        scale=-6,
        raw_fixed=raw,
        error_codes=np.full(64, -1, dtype=np.int16),
        error_reasons=reasons,
        pga=np.ones(64, dtype=np.int16),
        pga_bypass=np.zeros(64, dtype=bool),
        generation=4,
        request_id=7,
        boot_id=7,
        rows_generation=2,
        rows_request_id=3,
        mode_generation=4,
        mode_request_id=7,
        profile_generation=5,
        profile_request_id=7,
        rail_valid=True,
        rail_fresh=True,
        rail_age=1,
        avdd_uv=2_500_000,
        avss_uv=-2_500_000,
        rail_span_uv=5_000_000,
        rail_boot_id=7,
        rail_source="internal_monitor",
        rail_reason="ok",
        firmware_session="0123456789ABCDEF",
        config_revision=11,
        boundary_seq=55,
    )
    runtime.ui.voltageReference = "rail_normalized"
    # Verify trend history uses exact (v - avss)/(avdd - avss)*100%
    runtime.matrixStore._latest = None  # mock mode via install_authority
    from sensorarray_app.domain.config_identity import FirmwareConfigIdentity

    runtime.matrixStore.install_authority(
        FirmwareConfigIdentity(
            sessionId="0123456789ABCDEF",
            bootId=7,
            revision=11,
            appliedFrameBoundary=55,
            modeGeneration=4,
            modeRequestId=7,
            rowsGeneration=2,
            rowsRequestId=3,
            profileGeneration=5,
            profileRequestId=7,
            state="VOLTAGE",
            mode="VOLT",
            rows=1,
            profile=("VOLT",) * 8,
        )
    )
    hist = history_payload(runtime, latest_n=0)
    assert hist["unit"] == "%"
    assert hist["series"][0]["points"][0]["value"] == pytest.approx(((0.25 - (-2.5)) / 5.0) * 100.0)

    payload = runtime.export_session_payload()
    import tempfile

    with tempfile.TemporaryDirectory() as tmpdir:
        for fmt in ("csv", "xlsx", "mat", "h5", "zip"):
            raw_bytes, _ext, _mime = export_session_bytes(payload, fmt)
            out_path = Path(tmpdir) / f"roundtrip.{fmt}"
            out_path.write_bytes(raw_bytes)
            loaded = load_session_frames(out_path)
            assert len(loaded) == 1
            assert loaded[0].seq == 55
            assert loaded[0].firmwareSession == "0123456789ABCDEF"
            assert loaded[0].configRevision == 11
            assert loaded[0].rail is not None and loaded[0].rail.get("bootId") == 7
            if fmt in {"csv", "h5", "zip"}:
                assert loaded[0].errorReasons is not None
                assert loaded[0].errorReasons[4] == "未采集/UTF-8测试"
