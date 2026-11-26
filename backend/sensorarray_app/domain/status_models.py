from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Literal

TransportSource = Literal["serial", "ble", "wifi", "replay", "host"]
TransportChannel = Literal["data", "log", "ctrl", "host"]


class DisplayMode(str, Enum):
    ABSOLUTE_C = "absolute_pf"
    DELTA_PERCENT = "delta_percent"


class MeasurementDomain(str, Enum):
    AUTO = "auto"
    CAPACITANCE = "capacitance"
    VOLTAGE = "voltage"
    RESISTANCE = "resistance"


@dataclass(frozen=True)
class TransportEnvelope:
    source: TransportSource
    channel: str
    deviceId: str
    sessionGeneration: int
    receivedMonotonicNs: int
    receivedWallTime: float
    rawPayload: bytes
    remoteAddress: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    connectionGeneration: int = 0
    bootId: int | None = None
    ownerToken: str = ""


@dataclass(frozen=True)
class BatteryTelemetry:
    batteryMv: int | None
    batteryState: str
    reason: str
    fresh: bool | None
    ageFrames: int | None
    railUv: int | None
    railValid: bool | None
    railState: str | None
    railErrorUv: int | None
    ain8DiffUv: int | None
    aincomGndUv: int | None
    ain8GndUv: int | None
    zeroMeanUv: int | None
    zeroStdUv: int | None
    statusByte: int | None
    drdyGenerationDelta: int | None
    adsChipId: int | None
    receivedTime: float
    rawFields: dict[str, str] = field(default_factory=dict)
    valid: bool | None = None
    ageMs: int | None = None
    periodMs: int | None = None
    due: bool | None = None
    runCount: int | None = None
    validRunCount: int | None = None
    invalidRunCount: int | None = None
    skipCount: int | None = None
    deferCount: int | None = None
    boundaryCount: int | None = None
    restoreFailureCount: int | None = None
    retryCount: int | None = None
    retryLimit: int | None = None
    retryLastCount: int | None = None
    retryTotalCount: int | None = None
    unstableCount: int | None = None
    timeoutCount: int | None = None
    spreadRaw: int | None = None
    spreadMaximumRaw: int | None = None
    rawAdc: int | None = None
    batteryDividerNumerator: int | None = None
    batteryDividerDenominator: int | None = None
    vbiasEnabled: bool | None = None
    sampleCount: int | None = None
    sampleAverageUs: int | None = None
    sampleMaximumUs: int | None = None
    restoreResult: str | None = None
    lastGoodBatteryMv: int | None = None
    lastGoodValid: bool | None = None
    lastGoodFresh: bool | None = None
    lastGoodAgeMs: int | None = None
    lastGoodFrame: int | None = None
    lastGoodSource: str | None = None
    lastGoodReason: str | None = None
    bootId: int | None = None


@dataclass(frozen=True)
class RailTelemetry:
    """Typed read-only ADS analogue rail-span telemetry."""

    railSpanUv: int | None
    valid: bool | None
    fresh: bool | None
    age: int | None
    ageMs: int | None
    source: str
    reason: str
    timestamp: float
    rawFields: dict[str, str] = field(default_factory=dict)
    avddUv: int | None = None
    avssUv: int | None = None
    bootId: int | None = None
    splitUv: int | None = None
    aincomUv: int | None = None
    uncertaintyUv: int | None = None
    calUs: int | None = None
    firmwareSession: str = ""
    ownerToken: str = ""

    @property
    def spanUv(self) -> int | None:
        if self.railSpanUv is not None:
            return self.railSpanUv
        if self.avddUv is None or self.avssUv is None:
            return None
        return int(self.avddUv) - int(self.avssUv)


class LogCategory(str, Enum):
    MEASUREMENT = "MEASUREMENT"
    CONTROL = "CONTROL"
    LIFECYCLE = "LIFECYCLE"
    FAULT = "FAULT"
    DIAGNOSTIC = "DIAGNOSTIC"
    HOST = "HOST"


@dataclass(frozen=True)
class BootInfo:
    boot: int | None
    bootId: int
    reset: str
    stage: str
    err: str
    seq: int | None = None
    heap: int | None = None
    heapMin: int | None = None
    prevStage: str | None = None
    prevErr: str | None = None
    prevHeap: int | None = None
    guard: str | None = None
    autoRestarts: int | None = None
    windowAgeS: int | None = None
    ready: bool | None = None
    sessionGeneration: int = 0
    connectionGeneration: int = 0
    rawFields: dict[str, str] = field(default_factory=dict)
    ownerToken: str = ""


@dataclass(frozen=True)
class ReadyInfo:
    ready: bool
    stage: str
    err: str
    bootId: int | None
    boot: int | None
    sessionGeneration: int = 0
    connectionGeneration: int = 0
    rawFields: dict[str, str] = field(default_factory=dict)
    ownerToken: str = ""


@dataclass(frozen=True)
class ProtocolInfo:
    version: str
    wires: str
    ctrlMax: int
    dataMax: int
    channels: tuple[str, ...]
    compatible: bool
    incompatibility: str = ""
    rawFields: dict[str, str] = field(default_factory=dict)
    capabilities: tuple[str, ...] = ()
    legacyGenPolicy: str = ""
    railMonitorCapability: str = "unknown"
    adcCrc: str = ""
    usbBackendCapability: str = ""
    supportsConfigIdentity: bool = False
    supportsConfigQuery: bool = False
    supportsSession64: bool = False
    supportsCaps2: bool = False


@dataclass(frozen=True)
class BuildInfo:
    idf: str
    target: str
    project: str
    proto: str
    rawFields: dict[str, str] = field(default_factory=dict)
    version: str = ""
    elfSha256: str = ""


@dataclass(frozen=True)
class PerformanceInfo:
    kind: str
    physicalCaptureFps: float | None = None
    emittedFps: float | None = None
    outputFps: float | None = None
    firmwareDrops: int | None = None
    outputFpsBySink: tuple[float, ...] = ()
    firmwareDropsBySink: tuple[int, ...] = ()
    queueDepthBySink: tuple[int, ...] = ()
    sequenceStart: int | None = None
    sequenceEnd: int | None = None
    frameCount: int | None = None
    staleFrames: int | None = None
    mixedFrames: int | None = None
    invalidFrames: int | None = None
    sourceTransport: str = ""
    sessionGeneration: int = 0
    connectionGeneration: int = 0
    bootId: int | None = None
    metrics: dict[str, Any] = field(default_factory=dict)
    rawFields: dict[str, str] = field(default_factory=dict)
    ownerToken: str = ""


@dataclass(frozen=True)
class UsbStreamInfo:
    mode: str
    dataEvery: int
    diagEvery: int
    state: str = "snapshot"
    rawFields: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class FdcIsolationInfo:
    sd: str
    verified: bool
    restartRequired: bool
    state: str = "snapshot"
    requestId: int | None = None
    error: str | None = None
    rawFields: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class CalibrationInfo:
    source: str
    schema: int | None
    valid: bool
    boardId: str | None
    hardwareRev: int | None
    payloadLength: int | None
    state: str = "snapshot"
    rawFields: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class RecoveryEvent:
    kind: str
    oldBootId: int | None = None
    newBootId: int | None = None
    expected: bool = False
    resetReason: str = "unknown"
    details: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class RestartEvent:
    phase: str
    requestId: int | None = None
    kind: str = "manual"
    oldBootId: int | None = None
    newBootId: int | None = None
    error: str | None = None
    rawFields: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class LogRecord:
    timestamp: float
    monotonicTime: int
    source: str
    channel: str
    tag: str
    severity: str
    rawText: str
    parsedFields: dict[str, str]
    recognised: bool
    sessionGeneration: int
    deviceTimestamp: str | None = None
    category: str = LogCategory.DIAGNOSTIC.value
    connectionGeneration: int = 0
    bootId: int | None = None
    ownerToken: str = ""


@dataclass(frozen=True)
class CommandAccepted:
    commandId: int
    oldRows: int | None
    requestedRows: int | None
    generation: int | None
    sessionGeneration: int
    rawText: str


@dataclass(frozen=True)
class CommandApplied:
    commandId: int
    seq: int | None
    oldRows: int | None
    newRows: int | None
    generation: int | None
    sessionGeneration: int
    rawText: str


@dataclass(frozen=True)
class CommandTransactionEvent:
    """Protocol-neutral accepted/applied/failed command transaction update."""

    commandType: str
    phase: str
    requestId: int | None = None
    state: str | None = None
    oldValue: Any | None = None
    requestedValue: Any | None = None
    appliedValue: Any | None = None
    generation: int | None = None
    frameSeq: int | None = None
    error: str | None = None
    rawFields: dict[str, str] = field(default_factory=dict)
    sessionGeneration: int = 0
    rawText: str = ""
    firmwareSession: str = ""
    bootId: int | None = None
    configRevision: int | None = None
    boundarySeq: int | None = None
    identityKnown: bool | None = None
    connectionGeneration: int = 0
    ownerToken: str = ""


@dataclass(frozen=True)
class AdsDiagnosticEvent:
    """Structured ADS identity or active-check diagnostic event.

    The chip remains a string so ``chip=unknown,valid=0`` cannot accidentally
    become an ADS1262 identity through a numeric default.
    """

    eventType: str
    state: str
    requestId: int | None = None
    chip: str = "unknown"
    identityValid: bool | None = None
    ok: bool | None = None
    requestedSamples: int | None = None
    freshSamples: int | None = None
    changedSamples: int | None = None
    periodMinUs: int | None = None
    periodAverageUs: int | None = None
    periodMaxUs: int | None = None
    spiErrors: int | None = None
    drdyTimeouts: int | None = None
    staleSamples: int | None = None
    statusErrors: int | None = None
    resetCount: int | None = None
    restoreResult: str | None = None
    durationUs: int | None = None
    rawFields: dict[str, str] = field(default_factory=dict)
    sessionGeneration: int = 0
    rawText: str = ""


@dataclass(frozen=True)
class TransportStateEvent:
    source: str
    state: str
    sessionGeneration: int
    message: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    ownerToken: str = ""


@dataclass(frozen=True)
class ParserErrorEvent:
    source: str
    channel: str
    reason: str
    detail: str
    sessionGeneration: int
    rawText: str = ""


@dataclass(frozen=True)
class DiagnosticSummary:
    transportBytes: int = 0
    transportPackets: int = 0
    parserFrames: int = 0
    parserRejects: int = 0
    crcFailures: int = 0
    sequenceGaps: int = 0
    fragmentDrops: int = 0
    hostQueueDrops: int = 0
    historyOverwrites: int = 0
    renderSkipped: int = 0
    visualFps: float = 0.0
    parserFps: float = 0.0
    storedFps: float = 0.0
