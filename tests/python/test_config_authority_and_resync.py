from __future__ import annotations

import time

import numpy as np

from sensorarray_app.app.configuration import AppConfiguration
from sensorarray_app.domain.config_identity import (
    ConfigurationSnapshotEvent,
    DomainTerminalStatus,
    FirmwareConfigIdentity,
    FrameIdentity,
)
from sensorarray_app.domain.models import CapacitanceFrame, CommandTransactionEvent, TransportEnvelope
from sensorarray_app.protocol.registry import ProtocolRegistry
from sensorarray_app.services.command_service import CommandService
from sensorarray_app.services.device_synchronizer import DeviceSynchronizer
from sensorarray_backend.core.runtime import BackendRuntime


def _make_config_event(
    *,
    session_id: str = "1122334455667788",
    boot_id: int = 7,
    rev: int = 10,
    boundary: int = 8953,
    mode: str = "CAP",
    rows: int = 8,
    profile: tuple[str, ...] = ("CAP",) * 8,
    mgen: int = 4,
    mrid: int = 9,
    rgen: int = 2,
    rrid: int = 1,
    pgen: int = 5,
    prid: int = 9,
    mterm_id: int = 9,
    mterm_outcome: str = "applied",
    mterm_err: int = 0,
    rterm_id: int = 1,
    rterm_outcome: str = "none",
    rterm_err: int = 0,
    pterm_id: int = 9,
    pterm_outcome: str = "none",
    pterm_err: int = 0,
    session_gen: int = 1,
    conn_gen: int = 1,
    owner: str = "own1",
) -> ConfigurationSnapshotEvent:
    ident = FirmwareConfigIdentity(
        sessionId=session_id,
        bootId=boot_id,
        revision=rev,
        appliedFrameBoundary=boundary,
        modeGeneration=mgen,
        modeRequestId=mrid,
        rowsGeneration=rgen,
        rowsRequestId=rrid,
        profileGeneration=pgen,
        profileRequestId=prid,
        state="CAPACITANCE" if mode == "CAP" else "VOLTAGE",
        mode=mode,
        rows=rows,
        profile=profile,
    )
    return ConfigurationSnapshotEvent(
        identity=ident,
        stateError=0,
        stateErrorHex="0x0",
        modeTerminal=DomainTerminalStatus(mterm_id, mterm_outcome, mterm_err, f"0x{mterm_err:x}"),
        profileTerminal=DomainTerminalStatus(pterm_id, pterm_outcome, pterm_err, f"0x{pterm_err:x}"),
        rowsTerminal=DomainTerminalStatus(rterm_id, rterm_outcome, rterm_err, f"0x{rterm_err:x}"),
        sessionGeneration=session_gen,
        connectionGeneration=conn_gen,
        ownerToken=owner,
    )


def test_historical_246_cap_outcome_unknown_converges_and_admits_all_frames() -> None:
    runtime = BackendRuntime(AppConfiguration())
    runtime.commands.begin_connection(1)
    # Initial VOLT authority (mgen=3, mrid=8, rgen=2, rrid=1)
    volt_cfg = _make_config_event(rev=9, boundary=8900, mode="VOLT", profile=("VOLT",) * 8, mgen=3, mrid=8, mterm_id=8)
    runtime.commands.apply_config_snapshot(volt_cfg)
    runtime.matrixStore.begin_connection(1, owner_token="own1")
    runtime.matrixStore.install_authority(volt_cfg.identity, owner_token="own1")

    sent: list[str] = []
    rec = runtime.commands.request_mode("CAP", sent.append)
    assert sent == ["MODE=CAP"]
    runtime.commands.handle(
        CommandTransactionEvent(
            commandType="mode",
            phase="accepted",
            requestId=9,
            state="accepted",
            oldValue="VOLT",
            requestedValue="CAP",
            sessionGeneration=runtime.commands.sessionGeneration,
        )
    )
    # Force pending timeout -> outcome_unknown (historical stuck state)
    rec.sentMonotonic -= 60.0
    timed_out = runtime.commands.timeout_old()
    assert timed_out
    assert runtime.commands.transitionState == "outcome_unknown"
    assert runtime.commands.resyncRequired is True

    # Firmware responds to CONFIG? with CAP authority (mgen=4/mrid=9, C.gen/rid=2/1 belongs to ROWS!)
    cap_cfg = _make_config_event(rev=10, boundary=8953, mode="CAP", profile=("CAP",) * 8, mgen=4, mrid=9, mterm_id=9, rgen=2, rrid=1)
    runtime.commands.apply_config_snapshot(cap_cfg)
    runtime.matrixStore.install_authority(cap_cfg.identity, owner_token="own1")
    assert runtime.commands.appliedMode == "CAP"
    assert runtime.commands.pendingMode is None
    assert rec.state == "RESYNC_CONFIRMED_APPLIED"

    vals = np.full(64, 12.5, dtype=np.float64)
    raw = np.full(64, 12_500_000, dtype=np.int64)
    valid = np.ones(64, dtype=bool)
    accepted_count = 0
    for seq in range(8953, 8953 + 246):
        frame = CapacitanceFrame(
            seq=seq,
            timestampUs=seq * 1000,
            rows=8,
            cells=64,
            generation=2,  # ROWS generation != mgen=4 — completely legal!
            requestId=1,   # ROWS requestId != mrid=9 — completely legal!
            rowFreshMask=0xFF,
            primaryFreshMask=0xFF,
            secondaryFreshMask=0xFF,
            badStaleCount=0,
            badMixedCount=0,
            badInvalidCount=0,
            rawFixedValues=raw,
            rawPfValues=vals,
            correctedPfValues=vals,
            validMask=valid,
            sourceTransport="serial",
            sessionGeneration=runtime.commands.sessionGeneration,
            connectionGeneration=1,
            bootId=7,
            ownerToken="own1",
            receivedTime=1.0,
            receivedMonotonicNs=1000,
            identity=FrameIdentity(
                session="1122334455667788",
                bootId=7,
                revision=10,
                modeGeneration=4,
                modeRequestId=9,
                rowsGeneration=2,
                rowsRequestId=1,
                profileGeneration=5,
                profileRequestId=9,
            ),
        )
        if runtime.matrixStore.add_capacitance(frame):
            accepted_count += 1
    assert accepted_count == 246


def test_same_rev_reconciles_unknown_terminal_and_cross_reconnect_session_check() -> None:
    svc = CommandService()
    svc.reset_session(1)
    sent: list[str] = []
    rec = svc.request_mode("VOLT", sent.append)
    svc.handle(
        CommandTransactionEvent(
            commandType="mode",
            phase="outcome_query_required",
            requestId=11,
            state="outcome_query_required",
            identityKnown=False,
            error="terminal_too_long",
            sessionGeneration=1,
        )
    )
    assert rec.state == "OUTCOME_UNKNOWN"
    assert svc.resyncRequired is True

    # First CONFIG snapshot with rev=4 establishes authority and resolves terminal id=11
    cfg1 = _make_config_event(rev=4, mode="VOLT", profile=("VOLT",) * 8, mterm_id=11, mterm_outcome="applied")
    svc.apply_config_snapshot(cfg1)
    assert rec.state == "RESYNC_CONFIRMED_APPLIED"

    # Reconnect without reboot (same session_id) resolves a pending command via same rev
    svc.begin_connection(2)
    rec2 = svc.request_rows(4, sent.append)
    rec2.state = "OUTCOME_UNKNOWN"
    rec2.firmwareId = 15
    cfg2 = _make_config_event(
        rev=4,  # same rev!
        mode="VOLT",
        rows=4,
        profile=("VOLT",) * 8,
        mterm_id=11,
        rterm_id=15,
        rterm_outcome="rejected",
        rterm_err=0x102,
        conn_gen=2,
    )
    svc.apply_config_snapshot(cfg2)
    assert rec2.state == "RESYNC_CONFIRMED_NOT_APPLIED"

    # Different firmwareSession (device rebooted) NEVER resolves old session's OUTCOME_UNKNOWN
    svc.begin_connection(3)
    rec3 = svc.request_mode("RES", sent.append)
    rec3.state = "OUTCOME_UNKNOWN"
    rec3.firmwareId = 20
    reboot_cfg = _make_config_event(session_id="9988776655443322", boot_id=8, rev=1, mode="RES", profile=("RES",) * 8, mterm_id=20, mterm_outcome="applied", conn_gen=3)
    svc.apply_config_snapshot(reboot_cfg)
    assert rec3.state == "ABORTED_BY_REBOOT"


def test_rows_error_clears_pending_rows_and_config_busy_is_cleanly_rejected() -> None:
    svc = CommandService()
    svc.reset_session(1)
    sent: list[str] = []
    rec = svc.request_rows(4, sent.append)
    assert svc.pendingRows == 4
    svc.handle(
        CommandTransactionEvent(
            commandType="rows",
            phase="error",
            requestId=None,
            state="error",
            error="ERR,cmd=ROWS,err=invalid_state",
            sessionGeneration=1,
        )
    )
    assert svc.pendingRows is None
    assert rec.state == "ERROR"

    rec2 = svc.request_mode("VOLT", sent.append)
    svc.handle(
        CommandTransactionEvent(
            commandType="mode",
            phase="rejected",
            requestId=None,
            state="config_busy",
            error="config_busy",
            sessionGeneration=1,
        )
    )
    assert rec2.state == "ERROR"
    assert svc.pendingMode is None


def test_synchronizer_coalesces_resync_and_hits_unresolved_after_budget() -> None:
    from sensorarray_app.domain.models import ProtocolInfo

    sent: list[str] = []
    sync = DeviceSynchronizer(sent.append, query_timeout=0.2, maximum_query_retries=1, maximum_resync_attempts=3)
    sync.start("serial", session_generation=1, connection_generation=1, owner_token="own1")
    sync.protocol = ProtocolInfo(
        version="2",
        wires="C,V,R,M",
        ctrlMax=256,
        dataMax=2048,
        channels=("data", "log"),
        compatible=True,
        supportsConfigIdentity=True,
        supportsConfigQuery=True,
    )
    sync._outstanding = ""
    sync.status.state = "SYNCED"
    sync.status.phase = "COMPLETE"

    assert sync.request_resync("gate_reject_1") is True
    assert sync.request_resync("gate_reject_2") is False  # coalesced!
    assert sent.count("CONFIG?") == 1
    assert not any(cmd.startswith(("MODE=", "ROWS=", "ROWMODES=")) for cmd in sent)

    # Exhaust bounded resync budget by advancing ticks past query deadlines
    for _ in range(12):
        sync._queryDeadline = time.monotonic() - 1.0
        sync._nextRetryAt = time.monotonic() - 1.0
        sync.tick()
        if sync.status.state == "UNRESOLVED":
            break
    assert sync.status.state == "UNRESOLVED"
    assert not any(cmd.startswith(("MODE=", "ROWS=", "ROWMODES=")) for cmd in sent)


def test_registry_decodes_config_busy_and_outcome_query_required_lines() -> None:
    registry = ProtocolRegistry()
    env = TransportEnvelope(
        source="serial",
        channel="log",
        deviceId="COM1",
        sessionGeneration=1,
        receivedMonotonicNs=10,
        receivedWallTime=1.0,
        rawPayload=b"MACK,id=3,state=rejected,reason=config_busy\nERR,cmd=ROWS,err=bad_arg\n",
    )
    events = [ev for ev in registry.feed(env) if isinstance(ev, CommandTransactionEvent)]
    assert len(events) == 2
    assert events[0].commandType == "mode"
    assert events[0].state == "rejected"
    assert events[1].commandType == "rows"
    assert events[1].phase == "rejected"


def test_v2_rowmodes_applied_refreshes_config_authority_and_accepts_mixed_frames() -> None:
    from sensorarray_app.domain.models import ProtocolInfo

    runtime = BackendRuntime(AppConfiguration())
    sent: list[str] = []
    runtime.synchronizer.sender = sent.append
    runtime.commands.reset_session(1)
    runtime.commands.begin_connection(1)
    runtime.matrixStore.begin_connection(1, owner_token="own1")
    runtime.synchronizer.protocol = ProtocolInfo(
        version="2",
        wires="ascii",
        ctrlMax=512,
        dataMax=2304,
        channels=("CTRL", "DATA", "LOG", "LIFECYCLE"),
        compatible=True,
        supportsConfigIdentity=True,
        supportsConfigQuery=True,
        supportsSession64=True,
    )
    runtime.synchronizer.status.source = "serial"
    runtime.synchronizer.status.state = "SYNCED"
    runtime.synchronizer.status.phase = "COMPLETE"

    cap_cfg = _make_config_event(rev=10, boundary=100, mode="CAP", profile=("CAP",) * 8, mgen=1, mrid=1, mterm_id=1)
    runtime._handle_configuration_snapshot_event(cap_cfg)
    assert runtime.commands.currentAuthority is not None
    assert runtime.commands.currentAuthority.revision == 10

    mixed_profile = ("RES", "VOLT", "VOLT", "CAP", "CAP", "VOLT", "VOLT", "RES")
    runtime.commands.request_row_modes(mixed_profile, sent.append)
    runtime._handle_command_event(
        CommandTransactionEvent(
            commandType="row_modes",
            phase="accepted",
            requestId=5,
            state="accepted",
            oldValue=("CAP",) * 8,
            requestedValue=mixed_profile,
            sessionGeneration=1,
            ownerToken="own1",
        )
    )
    sent.clear()
    runtime._handle_command_event(
        CommandTransactionEvent(
            commandType="row_modes",
            phase="applied",
            requestId=5,
            generation=2,
            frameSeq=200,
            state="applied",
            oldValue=("CAP",) * 8,
            appliedValue=mixed_profile,
            firmwareSession="1122334455667788",
            bootId=7,
            configRevision=11,
            sessionGeneration=1,
            ownerToken="own1",
        )
    )
    assert runtime.commands.currentAuthority is None
    assert sent == ["CONFIG?"]

    mixed_cfg = _make_config_event(
        rev=11,
        boundary=200,
        mode="MIXED",
        profile=mixed_profile,
        mgen=2,
        mrid=5,
        rgen=2,
        rrid=1,
        pgen=2,
        prid=5,
        pterm_id=5,
        pterm_outcome="applied",
    )
    runtime._handle_configuration_snapshot_event(mixed_cfg)
    assert runtime.commands.currentAuthority is not None
    assert runtime.commands.currentAuthority.revision == 11
    assert runtime.commands.currentAuthority.mode == "MIXED"


def test_v2_safe_state_mode_none_surfaces_error_and_safe_quarantine() -> None:
    runtime = BackendRuntime(AppConfiguration())
    runtime.commands.reset_session(1)
    runtime.commands.begin_connection(1)
    runtime.matrixStore.begin_connection(1, owner_token="own1")

    safe_ident = FirmwareConfigIdentity(
        sessionId="1122334455667788",
        bootId=7,
        revision=3,
        appliedFrameBoundary=15,
        modeGeneration=2,
        modeRequestId=0,
        rowsGeneration=1,
        rowsRequestId=0,
        profileGeneration=2,
        profileRequestId=0,
        state="SAFE",
        mode="NONE",
        rows=8,
        profile=("CAP",) * 8,
    )
    safe_cfg = ConfigurationSnapshotEvent(
        identity=safe_ident,
        stateError=0,
        stateErrorHex="0x0",
        modeTerminal=DomainTerminalStatus(1, "rejected", 0x106, "0x106"),
        profileTerminal=DomainTerminalStatus(1, "rejected", 0x106, "0x106"),
        rowsTerminal=DomainTerminalStatus(0, "none", 0, "0x0"),
        sessionGeneration=1,
        connectionGeneration=1,
        ownerToken="own1",
    )
    runtime._handle_configuration_snapshot_event(safe_cfg)
    assert runtime.commands.transitionState == "error"
    assert runtime.commands.deviceState == "SAFE"
    assert "0x106" in runtime.commands.modeError
    snap = runtime.matrixStore.snapshot()
    assert snap.quarantinedReason == "DEVICE_SAFE_NO_ACTIVE_MODE"


def test_install_authority_preserves_matching_post_mapp_frame_without_flicker() -> None:
    from sensorarray_app.domain.models import MeasurementFrame

    runtime = BackendRuntime(AppConfiguration())
    runtime.commands.reset_session(1)
    runtime.commands.begin_connection(1)
    runtime.matrixStore.begin_connection(1, owner_token="own1")
    res_cfg = _make_config_event(
        rev=5,
        boundary=80,
        mode="RES",
        profile=("RES",) * 8,
        mgen=5,
        mrid=4,
        rgen=1,
        rrid=0,
        pgen=5,
        prid=4,
        mterm_id=4,
        mterm_outcome="applied",
    )
    runtime._handle_configuration_snapshot_event(res_cfg)

    sent: list[str] = []
    runtime.commands.request_mode("VOLT", sent.append)
    runtime._handle_command_event(
        CommandTransactionEvent(
            commandType="mode",
            phase="accepted",
            requestId=5,
            state="accepted",
            oldValue="RES",
            requestedValue="VOLT",
            sessionGeneration=1,
            ownerToken="own1",
        )
    )
    runtime._handle_command_event(
        CommandTransactionEvent(
            commandType="mode",
            phase="applied",
            requestId=5,
            generation=6,
            frameSeq=91,
            state="applied",
            oldValue="RES",
            appliedValue="VOLT",
            firmwareSession="1122334455667788",
            bootId=7,
            configRevision=6,
            sessionGeneration=1,
            ownerToken="own1",
        )
    )

    volt_frame = MeasurementFrame(
        mode="VOLT",
        seq=91,
        timestampUs=91_000,
        rows=8,
        cells=64,
        generation=6,
        requestId=5,
        unit="V",
        scale=-6,
        format="uv_i32_xhh",
        rawFixedValues=np.full(64, 1_000, dtype=np.int64),
        physicalValues=np.full(64, 0.001, dtype=np.float64),
        validMask=np.ones(64, dtype=bool),
        freshMask=np.ones(64, dtype=bool),
        errorMask=np.zeros(64, dtype=bool),
        errorCodes=np.full(64, -1, dtype=np.int16),
        errorReasons=tuple("" for _ in range(64)),
        pgaValues=np.full(64, 1, dtype=np.int16),
        pgaBypassMask=np.zeros(64, dtype=bool),
        reference="internal",
        railValid=True,
        railAgeFrames=1,
        avddUv=3_350_000,
        avssUv=-1_795_000,
        matrixReferenceUv=2_500_000,
        referenceResistorOhms=10_000.0,
        durationUs=10_000,
        transitionDurationUs=1_000,
        gainChangeCount=0,
        overrangeCount=0,
        autorangeAttemptCount=0,
        autorangeFallbackCount=0,
        recoveredRetryCount=0,
        drdyTimeoutCount=0,
        staleCount=0,
        spiErrorCount=0,
        badCellCount=0,
        expectedMask=0xFFFFFFFFFFFFFFFF,
        acquiredMask=0xFFFFFFFFFFFFFFFF,
        sourceTransport="serial",
        sessionGeneration=1,
        connectionGeneration=1,
        bootId=7,
        ownerToken="own1",
        receivedTime=1.0,
        receivedMonotonicNs=1_000,
        identity=FrameIdentity(
            session="1122334455667788",
            bootId=7,
            revision=6,
            modeGeneration=6,
            modeRequestId=5,
            rowsGeneration=1,
            rowsRequestId=0,
            profileGeneration=6,
            profileRequestId=5,
        ),
    )
    assert runtime.matrixStore.add_measurement(volt_frame) is True
    assert runtime.matrixStore.snapshot().seq == 91

    volt_cfg = _make_config_event(
        rev=6,
        boundary=91,
        mode="VOLT",
        profile=("VOLT",) * 8,
        mgen=6,
        mrid=5,
        rgen=1,
        rrid=0,
        pgen=6,
        prid=5,
        mterm_id=5,
        mterm_outcome="applied",
    )
    runtime._handle_configuration_snapshot_event(volt_cfg)
    snap = runtime.matrixStore.snapshot()
    assert snap.seq == 91
    assert snap.quarantinedReason == ""
    assert snap.configRevision == 6
