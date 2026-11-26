from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

import numpy as np

from sensorarray_app.domain.config_identity import FrameIdentity

RowMeasurementMode = Literal["CAP", "VOLT", "RES"]
WireRowMeasurementMode = Literal["CAP", "VOLT", "RES", "NONE"]


def normalize_row_modes(modes: Any) -> tuple[RowMeasurementMode, ...]:
    """Return one validated, immutable eight-row measurement profile.

    The firmware stores all eight row modes even when the current ``ROWS``
    geometry exposes fewer rows.  Normalising at the domain boundary prevents
    a partial UI draft or malformed log record from becoming applied state.
    """

    if isinstance(modes, str):
        tokens = tuple({"C": "CAP", "V": "VOLT", "R": "RES"}.get(char, char) for char in modes.strip().upper())
    else:
        try:
            tokens = tuple(str(mode).strip().upper() for mode in modes)
        except TypeError as exc:
            raise ValueError("row mode profile must be an iterable of eight modes") from exc
    if len(tokens) != 8:
        raise ValueError(f"row mode profile must contain exactly 8 modes, got {len(tokens)}")
    invalid = [mode for mode in tokens if mode not in {"CAP", "VOLT", "RES"}]
    if invalid:
        raise ValueError(f"unsupported row measurement mode: {invalid[0]}")
    return tokens  # type: ignore[return-value]


def normalize_wire_mixed_profile(modes: Any, rows: int) -> tuple[WireRowMeasurementMode, ...]:
    """Validate the firmware-8045 eight-character Mixed wire profile.

    ``ROWMODES`` configuration and an ``M`` frame profile are deliberately
    different types.  The configured profile is always eight C/V/R entries;
    the wire profile contains C/V/R in the active prefix and literal ``N`` in
    every inactive suffix position.
    """

    active_rows = int(rows)
    if not 1 <= active_rows <= 8:
        raise ValueError(f"mixed wire rows must be 1..8, got {rows}")
    if isinstance(modes, str):
        aliases = {"C": "CAP", "V": "VOLT", "R": "RES", "N": "NONE"}
        tokens = tuple(aliases.get(char, char) for char in modes.strip().upper())
    else:
        try:
            tokens = tuple(str(mode).strip().upper() for mode in modes)
        except TypeError as exc:
            raise ValueError("mixed wire profile must be an iterable of eight modes") from exc
    if len(tokens) != 8:
        raise ValueError(f"mixed wire profile must contain exactly 8 modes, got {len(tokens)}")
    aliases = {"C": "CAP", "V": "VOLT", "R": "RES", "N": "NONE"}
    normalized = tuple(aliases.get(token, token) for token in tokens)
    for index, mode in enumerate(normalized):
        if index < active_rows and mode not in {"CAP", "VOLT", "RES"}:
            raise ValueError(f"active mixed row {index + 1} cannot be {mode}")
        if index >= active_rows and mode != "NONE":
            raise ValueError(f"inactive mixed row {index + 1} must be N")
    return normalized  # type: ignore[return-value]


@dataclass(frozen=True)
class RowModeProfile:
    """Typed applied/pending state for the firmware's atomic eight-row profile."""

    modes: tuple[RowMeasurementMode, ...]
    generation: int = 0
    requestId: int | None = None
    pendingModes: tuple[RowMeasurementMode, ...] | None = None
    state: str = "applied"
    error: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "modes", normalize_row_modes(self.modes))
        if self.pendingModes is not None:
            object.__setattr__(self, "pendingModes", normalize_row_modes(self.pendingModes))
        if self.generation < 0:
            raise ValueError("row mode generation must be non-negative")
        if self.requestId is not None and self.requestId < 0:
            raise ValueError("row mode request ID must be non-negative")


# Public name used by the 8045 contract.  Retain RowModeProfile as a source
# compatibility alias for existing callers and saved setup profiles.
ConfiguredRowModeProfile = RowModeProfile


@dataclass(frozen=True)
class WireMixedProfile:
    modes: tuple[WireRowMeasurementMode, ...]
    rows: int

    def __post_init__(self) -> None:
        object.__setattr__(self, "rows", int(self.rows))
        object.__setattr__(self, "modes", normalize_wire_mixed_profile(self.modes, self.rows))

    @property
    def activeModes(self) -> tuple[RowMeasurementMode, ...]:
        return self.modes[: self.rows]  # type: ignore[return-value]

    @property
    def wire(self) -> str:
        encoded = {"CAP": "C", "VOLT": "V", "RES": "R", "NONE": "N"}
        return "".join(encoded[mode] for mode in self.modes)


@dataclass(frozen=True)
class CapacitanceFrame:
    seq: int
    timestampUs: int
    rows: int
    cells: int
    generation: int
    requestId: int
    rowFreshMask: int
    primaryFreshMask: int
    secondaryFreshMask: int
    badStaleCount: int
    badMixedCount: int
    badInvalidCount: int
    rawFixedValues: np.ndarray
    rawPfValues: np.ndarray
    correctedPfValues: np.ndarray
    validMask: np.ndarray
    sourceTransport: str
    sessionGeneration: int
    receivedTime: float
    receivedMonotonicNs: int
    deviceId: str = ""
    rawHeader: str = ""
    rawTrailer: str = ""
    expectedMask: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=bool))
    acquiredMask: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=bool))
    acquisitionMasksKnown: bool = False
    connectionGeneration: int = 0
    bootId: int | None = None
    identity: FrameIdentity | None = None
    ownerToken: str = ""

    @property
    def expectedBits(self) -> int:
        return _bool_mask_bits(self.expectedMask)

    @property
    def acquiredBits(self) -> int:
        return _bool_mask_bits(self.acquiredMask)


@dataclass(frozen=True)
class MeasurementFrame:
    """One CRC-verified current-firmware VOLT or RES text frame.

    ``rawFixedValues`` retains the firmware's integer fixed-point quantity and
    uses NaN only where the wire carried an ``Xhh`` token. ``physicalValues``
    is expressed in the SI unit named by ``unit`` (volts for VOLT and ohms for
    RES). The three masks are deliberately independent: a value can be valid
    but stale, and consumers must not infer freshness from validity.
    """

    mode: str
    seq: int
    timestampUs: int
    durationUs: int
    rows: int
    cells: int
    generation: int
    requestId: int
    unit: str
    scale: int
    format: str
    rawFixedValues: np.ndarray
    physicalValues: np.ndarray
    validMask: np.ndarray
    freshMask: np.ndarray
    errorMask: np.ndarray
    errorCodes: np.ndarray
    errorReasons: tuple[str, ...]
    pgaValues: np.ndarray
    pgaBypassMask: np.ndarray
    reference: str
    railValid: bool
    railAgeFrames: int
    avddUv: int
    avssUv: int
    matrixReferenceUv: int
    referenceResistorOhms: int
    transitionDurationUs: int
    gainChangeCount: int
    overrangeCount: int
    autorangeAttemptCount: int
    autorangeFallbackCount: int
    recoveredRetryCount: int
    drdyTimeoutCount: int
    staleCount: int
    spiErrorCount: int
    badCellCount: int
    sourceTransport: str
    sessionGeneration: int
    receivedTime: float
    receivedMonotonicNs: int
    deviceId: str = ""
    rawHeader: str = ""
    rawTrailer: str = ""
    rawFields: dict[str, str] = field(default_factory=dict)
    expectedMask: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=bool))
    acquiredMask: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=bool))
    acquisitionMasksKnown: bool = False
    connectionGeneration: int = 0
    bootId: int | None = None
    identity: FrameIdentity | None = None
    ownerToken: str = ""

    @property
    def expectedBits(self) -> int:
        return _bool_mask_bits(self.expectedMask)

    @property
    def acquiredBits(self) -> int:
        return _bool_mask_bits(self.acquiredMask)


@dataclass(frozen=True)
class RowMeasurement:
    """One physical eight-cell row in a heterogeneous measurement frame.

    ``physicalValues`` is expressed in ``unit``.  CAP rows deliberately use
    the same circuit-offset-corrected pF semantics as ``CapacitanceFrame``;
    ``rawFixedValues`` retains the unmodified pf6 integers from the wire.
    Invalid ``Xhh`` cells remain NaN and retain their firmware error code.
    """

    row: int
    mode: RowMeasurementMode
    unit: str
    scale: int
    rawFixedValues: np.ndarray
    physicalValues: np.ndarray
    validMask: np.ndarray
    freshMask: np.ndarray
    errorMask: np.ndarray
    errorCodes: np.ndarray
    errorReasons: tuple[str, ...]
    pgaValues: np.ndarray | None = None
    pgaBypassMask: np.ndarray | None = None
    reference: str | None = None
    railValid: bool | None = None
    railAgeFrames: int | None = None
    rawFields: dict[str, str] = field(default_factory=dict)
    expectedMask: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=bool))
    acquiredMask: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=bool))

    def __post_init__(self) -> None:
        if not (1 <= int(self.row) <= 8):
            raise ValueError(f"mixed row identity out of range: {self.row}")
        if self.mode not in {"CAP", "VOLT", "RES"}:
            raise ValueError(f"unsupported row measurement mode: {self.mode}")
        for name in ("rawFixedValues", "physicalValues", "validMask", "freshMask", "errorMask", "errorCodes"):
            values = np.asarray(getattr(self, name))
            if values.shape != (8,):
                raise ValueError(f"{name} must contain exactly 8 cells")
        for name in ("expectedMask", "acquiredMask"):
            values = np.asarray(getattr(self, name), dtype=bool)
            if values.shape != (8,):
                raise ValueError(f"{name} must contain exactly 8 cells")
        if len(self.errorReasons) != 8:
            raise ValueError("errorReasons must contain exactly 8 cells")
        for name in ("pgaValues", "pgaBypassMask"):
            values = getattr(self, name)
            if values is not None and np.asarray(values).shape != (8,):
                raise ValueError(f"{name} must contain exactly 8 cells")
        expectedUnitScale = {
            "CAP": ("pF", -6),
            "VOLT": ("V", -6),
            "RES": ("ohm", -3),
        }[self.mode]
        if (self.unit, self.scale) != expectedUnitScale:
            raise ValueError(
                f"{self.mode} row requires unit={expectedUnitScale[0]},scale={expectedUnitScale[1]}"
            )
        rawFinite = np.isfinite(np.asarray(self.rawFixedValues, dtype=np.float64))
        validMask = np.asarray(self.validMask, dtype=bool)
        errorMask = np.asarray(self.errorMask, dtype=bool)
        errorCodes = np.asarray(self.errorCodes, dtype=np.uint8)
        if not np.array_equal(validMask, rawFinite):
            raise ValueError("validMask must match finite raw fixed values")
        if not np.array_equal(errorMask, ~rawFinite):
            raise ValueError("errorMask must match invalid raw fixed values")
        if np.any(errorCodes[rawFinite] != 0):
            raise ValueError("valid cells cannot carry a firmware error code")
        expectedMask = np.asarray(self.expectedMask, dtype=bool)
        acquiredMask = np.asarray(self.acquiredMask, dtype=bool)
        freshMask = np.asarray(self.freshMask, dtype=bool)
        if np.any(acquiredMask & ~expectedMask):
            raise ValueError("acquiredMask must be a subset of expectedMask")
        if np.any(freshMask & ~acquiredMask):
            raise ValueError("freshMask must be a subset of acquiredMask")
        if self.mode == "CAP" and (self.pgaValues is not None or self.pgaBypassMask is not None):
            raise ValueError("CAP rows must not carry PGA metadata")
        if self.mode in {"VOLT", "RES"}:
            if (self.pgaValues is None) != (self.pgaBypassMask is None):
                raise ValueError("pgaValues and pgaBypassMask must be supplied together")
            if self.pgaValues is not None and not np.array_equal(
                np.asarray(self.pgaBypassMask, dtype=bool),
                (np.asarray(self.pgaValues, dtype=np.uint8) == 0) & acquiredMask & validMask,
            ):
                raise ValueError("pgaBypassMask must match zero-valued PGA literals on valid acquired cells")


@dataclass(frozen=True)
class MixedMeasurementFrame:
    """One CRC-verified atomic mixed-row frame.

    A frame is created only after the protocol layer has received one unique
    ``MR`` record for every active physical row and has verified profile
    identity plus the shared ``K`` CRC.  The backing geometry remains Nx8;
    row-specific units never collapse into a synthetic ``unit='mixed'``.
    """

    seq: int
    timestampUs: int
    rows: int
    cells: int
    rowsGeneration: int
    rowsRequestId: int
    profileGeneration: int
    profileRequestId: int
    profile: tuple[WireRowMeasurementMode, ...]
    rowFrames: tuple[RowMeasurement, ...]
    sourceTransport: str
    sessionGeneration: int
    receivedTime: float
    receivedMonotonicNs: int
    deviceId: str = ""
    rawHeader: str = ""
    rawTrailer: str = ""
    expectedMask: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=bool))
    acquiredMask: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=bool))
    connectionGeneration: int = 0
    bootId: int | None = None
    identity: FrameIdentity | None = None
    ownerToken: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "profile", normalize_wire_mixed_profile(self.profile, self.rows))
        object.__setattr__(self, "rowFrames", tuple(self.rowFrames))
        if not (1 <= int(self.rows) <= 8):
            raise ValueError(f"mixed frame rows out of range: {self.rows}")
        if self.cells != self.rows * 8:
            raise ValueError(f"mixed frame cells {self.cells} != rows*8 {self.rows * 8}")
        if min(self.rowsGeneration, self.rowsRequestId, self.profileGeneration, self.profileRequestId) < 0:
            raise ValueError("mixed frame generation and request IDs must be non-negative")
        rowIdentities = tuple(rowFrame.row for rowFrame in self.rowFrames)
        if len(self.rowFrames) != self.rows or set(rowIdentities) != set(range(1, self.rows + 1)):
            raise ValueError("mixed frame must contain exactly one record for every active row")
        for rowFrame in self.rowFrames:
            if rowFrame.mode != self.profile[rowFrame.row - 1]:
                raise ValueError(f"mixed row {rowFrame.row} mode does not match profile")
        expected = np.asarray(self.expectedMask, dtype=bool)
        acquired = np.asarray(self.acquiredMask, dtype=bool)
        if expected.shape != (self.cells,) or acquired.shape != (self.cells,):
            raise ValueError("mixed global expected/acquired masks must match active cells")
        if np.any(acquired & ~expected):
            raise ValueError("mixed acquiredMask must be a subset of expectedMask")

    @property
    def activeProfile(self) -> tuple[RowMeasurementMode, ...]:
        return self.profile[: self.rows]  # type: ignore[return-value]

    @property
    def wireProfile(self) -> str:
        return WireMixedProfile(self.profile, self.rows).wire

    @property
    def expectedBits(self) -> int:
        return _bool_mask_bits(self.expectedMask)

    @property
    def acquiredBits(self) -> int:
        return _bool_mask_bits(self.acquiredMask)


@dataclass(frozen=True)
class VoltageFrame:
    seq: int
    timestampUs: int
    durationUs: int
    valuesUv: np.ndarray
    validMask: np.ndarray
    sourceTransport: str
    sessionGeneration: int
    receivedTime: float
    frameType: str = "FAST_BINARY"
    droppedFrames: int = 0
    outputDecimatedFrames: int = 0
    crc32Frame: int | None = None
    crc32Computed: int | None = None


@dataclass(frozen=True)
class ResistanceFrame:
    seq: int
    timestampUs: int
    valuesOhm: np.ndarray
    validMask: np.ndarray
    sourceTransport: str
    sessionGeneration: int
    receivedTime: float
    formula: str = "log_value"


def _bool_mask_bits(values: np.ndarray) -> int:
    bits = 0
    for index, value in enumerate(np.asarray(values, dtype=bool).reshape(-1)):
        if bool(value):
            bits |= 1 << index
    return bits
