from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pytest

from sensorarray_app.domain.battery import parse_battery_fields
from sensorarray_app.domain.config_identity import (
    AdsFaultEvent,
    ConfigurationSnapshotEvent,
    PreviewFrameEvent,
    describe_esp_error,
)
from sensorarray_app.domain.models import (
    CapacitanceFrame,
    MeasurementFrame,
    MixedMeasurementFrame,
    ParserErrorEvent,
    ProtocolInfo,
    TransportEnvelope,
)
from sensorarray_app.protocol.registry import ProtocolRegistry
from sensorarray_app.services.device_synchronizer import DeviceSynchronizer
from sensorarray_app.store.matrix_store import MatrixStore

FIXTURE_ROOT = Path(__file__).resolve().parents[1] / "fixtures" / "config_identity"


def _envelope(payload: bytes, *, source: str = "serial", session_gen: int = 1, conn_gen: int = 1, owner: str = "own1") -> TransportEnvelope:
    return TransportEnvelope(
        source=source,
        channel="data",
        deviceId="COM_V2_GOLDEN",
        sessionGeneration=session_gen,
        receivedMonotonicNs=1_000_000_000,
        receivedWallTime=1_700_000_000.0,
        rawPayload=payload,
        connectionGeneration=conn_gen,
        ownerToken=owner,
    )


def test_v2_manifest_sha256_all_31_files_intact() -> None:
    manifest = json.loads((FIXTURE_ROOT / "MANIFEST.json").read_text(encoding="utf-8"))
    entries: dict[str, str] = manifest["sha256"]
    assert len(entries) == 31
    for filename, expected_sha in entries.items():
        path = FIXTURE_ROOT / filename
        assert path.exists(), f"missing fixture file: {filename}"
        actual_sha = hashlib.sha256(path.read_bytes()).hexdigest()
        assert actual_sha == expected_sha, f"SHA-256 mismatch for {filename}"


@pytest.mark.parametrize(
    "stem",
    sorted({path.stem for path in FIXTURE_ROOT.glob("*.frame")}),
)
def test_v2_golden_config_and_frame_pairs_parse_and_gate(stem: str) -> None:
    config_bytes = (FIXTURE_ROOT / f"{stem}.config").read_bytes()
    frame_bytes = (FIXTURE_ROOT / f"{stem}.frame").read_bytes()

    registry = ProtocolRegistry()
    config_events = [
        ev for ev in registry.feed(_envelope(config_bytes)) if isinstance(ev, ConfigurationSnapshotEvent)
    ]
    assert len(config_events) == 1
    cfg = config_events[0]
    assert cfg.identity.sessionId
    assert cfg.identity.revision > 0

    store = MatrixStore()
    store.begin_connection(1, owner_token="own1")
    store.install_authority(cfg.identity, owner_token="own1")

    frame_events = registry.feed(_envelope(frame_bytes))
    assert not any(isinstance(ev, ParserErrorEvent) for ev in frame_events), f"unexpected parser error in {stem}: {frame_events}"
    sci_frames = [
        ev for ev in frame_events if isinstance(ev, (CapacitanceFrame, MeasurementFrame, MixedMeasurementFrame))
    ]
    assert len(sci_frames) == 1
    frame = sci_frames[0]
    assert frame.identity is not None
    assert frame.identity.session == cfg.identity.sessionId
    assert frame.identity.revision == cfg.identity.revision

    if isinstance(frame, CapacitanceFrame):
        accepted = store.add_capacitance(frame)
    elif isinstance(frame, MeasurementFrame):
        accepted = store.add_measurement(frame)
    else:
        accepted = store.add_mixed(frame)
    assert accepted is True, f"MatrixStore rejected golden {stem}.frame: {store.lastGateReason}"


def _mutate_trailer_field(frame_bytes: bytes, key: str, replacement: str) -> bytes:
    lines = frame_bytes.decode("ascii").splitlines(keepends=True)
    last = lines[-1]
    assert last.startswith("K,"), f"expected K trailer, got {last!r}"
    mutated_last, count = re.subn(rf"({re.escape(key)}=)[^,\r\n]+", rf"\g<1>{replacement}", last, count=1)
    assert count == 1, f"failed to replace {key} in {last!r}"
    mutated = "".join([*lines[:-1], mutated_last]).encode("ascii")
    assert mutated != frame_bytes
    return mutated


def _mutate_header_field(frame_bytes: bytes, key: str, replacement: str) -> bytes:
    lines = frame_bytes.decode("ascii").splitlines(keepends=True)
    first = lines[0]
    mutated_first, count = re.subn(rf"({re.escape(key)}=)[^,\r\n]+", rf"\g<1>{replacement}", first, count=1)
    assert count == 1, f"failed to replace {key} in {first!r}"
    mutated = "".join([mutated_first, *lines[1:]]).encode("ascii")
    assert mutated != frame_bytes
    return mutated


@pytest.mark.parametrize(
    ("fixture_name", "mutator", "expected_reason"),
    [
        ("cap_1.frame", lambda b: _mutate_trailer_field(b, "session", "FFFFFFFFFFFFFFFF"), "trailer_identity_mismatch"),
        ("cap_1.frame", lambda b: _mutate_trailer_field(b, "bootId", "999"), "trailer_identity_mismatch"),
        ("cap_1.frame", lambda b: _mutate_trailer_field(b, "rev", "999"), "trailer_identity_mismatch"),
        ("cap_1.frame", lambda b: _mutate_trailer_field(b, "crc", "DEADBEEF"), "crc"),
        ("mixed_1.frame", lambda b: _mutate_header_field(b, "session", "0000000000000001"), "trailer_identity_mismatch"),
        ("volt_1.frame", lambda b: _mutate_header_field(b, "acquired", "0000000000000000"), "valid_outside_acquired"),
    ],
)
def test_v2_byte_mutations_are_detected_and_rejected(fixture_name: str, mutator, expected_reason: str) -> None:
    original = (FIXTURE_ROOT / fixture_name).read_bytes()
    mutated = mutator(original)
    assert mutated != original
    registry = ProtocolRegistry()
    events = registry.feed(_envelope(mutated))
    errors = [ev for ev in events if isinstance(ev, ParserErrorEvent)]
    assert errors, f"expected ParserErrorEvent for mutated {fixture_name}"
    assert errors[0].reason == expected_reason
    assert not any(isinstance(ev, (CapacitanceFrame, MeasurementFrame, MixedMeasurementFrame)) for ev in events)


def test_v2_valid_not_subset_of_acquired_rejected_even_with_valid_crc() -> None:
    from sensorarray_app.protocol.crc import crc32_reflected

    header = (
        "V,seq=1,ts=1000,rows=1,cells=8,gen=1,rid=1,mode=VOLT,unit=V,scale=-6,"
        "valid=00000000000000FF,fresh=00000000000000FF,error=0000000000000000,"
        "expected=00000000000000FF,acquired=0000000000000000,ref=AVDD_AVSS,"
        "rail=0,age=0,avdd=0,avss=0,vexc=0,rref=0,dur=0,tr=0,gc=0,ov=0,aa=0,fb=0,ir=0,to=0,st=0,spi=0,"
        "fmt=uv-x,n=8,bad=0,session=0123456789ABCDEF,bootId=1,rev=1,mgen=1,mrid=1,rgen=1,rrid=1,pgen=1,prid=1\n"
    )
    body = (
        header
        + "D0,1000,1000,1000,1000,1000,1000,1000,1000\n"
        + "P0,0101010101010101\n"
    ).encode("ascii")
    crc = crc32_reflected(body)
    full = body + f"K,seq=1,gen=1,rid=1,crc={crc:08X},session=0123456789ABCDEF,bootId=1,rev=1\n".encode("ascii")

    registry = ProtocolRegistry()
    events = registry.feed(_envelope(full))
    errors = [ev for ev in events if isinstance(ev, ParserErrorEvent)]
    assert errors
    assert errors[0].reason == "valid_outside_acquired"


def test_proto_version_b20_adsfault_and_battery_sentinel() -> None:
    registry = ProtocolRegistry()
    v2_events = registry.feed(
        _envelope(b"PROTO,version=2,caps=CONFIG|B20,session=0123456789ABCDEF,bootId=3\n")
    )
    assert any(isinstance(ev, ProtocolInfo) and ev.version == "2" for ev in v2_events)

    sent: list[str] = []
    sync = DeviceSynchronizer(sent.append)
    sync.start("serial", session_generation=1, connection_generation=1, owner_token="own1")
    sync.handle(
        ProtocolInfo(
            version="1",
            wires="C,V,R,M",
            ctrlMax=256,
            dataMax=2048,
            channels=("data", "log"),
            compatible=False,
            incompatibility="protocol v2 required",
            rawFields={},
        )
    )
    assert sync.status.state == "INCOMPATIBLE_FIRMWARE"

    b20_events = registry.feed(
        _envelope(b"B20,seq=5,rows=8,gen=1,rid=1,session=0123456789ABCDEF,bootId=3,rev=2,previewOnly=1\n")
    )
    assert any(isinstance(ev, PreviewFrameEvent) and ev.previewOnly for ev in b20_events)
    assert not any(isinstance(ev, (CapacitanceFrame, MeasurementFrame, MixedMeasurementFrame)) for ev in b20_events)

    fault_events = registry.feed(
        _envelope(b"ADSFAULT,bootId=3,seq=5,originalError=0x108,cleanupError=0x107\n")
    )
    assert any(
        isinstance(ev, AdsFaultEvent)
        and ev.originalError == 0x108
        and ev.originalErrorName == "ESP_ERR_INVALID_RESPONSE"
        and ev.cleanupErrorName == "ESP_ERR_TIMEOUT"
        for ev in fault_events
    )
    assert describe_esp_error(0x108) == "ESP_ERR_INVALID_RESPONSE"
    bat_unknown = parse_battery_fields(
        {"age": "4294967295", "lastGoodKnown": "0", "lastGoodAgeMs": "4294967295", "lastGoodMv": "3700"}
    )
    assert bat_unknown.ageFrames is None
    assert bat_unknown.lastGoodAgeMs is None
    assert bat_unknown.lastGoodBatteryMv is None
    bat_ok = parse_battery_fields({"age": "5", "blAgeMs": "1250"})
    assert bat_ok.ageFrames == 5
    assert bat_ok.lastGoodAgeMs == 1250
