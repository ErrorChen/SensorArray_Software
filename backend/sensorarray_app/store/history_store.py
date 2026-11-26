from __future__ import annotations

import threading
from dataclasses import dataclass

import numpy as np


_SIGNED_INT_MISSING = np.iinfo(np.int64).min


@dataclass
class HistorySlice:
    seq: np.ndarray
    timeSeconds: np.ndarray
    values: np.ndarray
    valid: np.ndarray
    fresh: np.ndarray
    expected: np.ndarray
    acquired: np.ndarray
    expectedKnown: np.ndarray
    acquiredKnown: np.ndarray
    freshKnown: np.ndarray
    error: np.ndarray
    rows: np.ndarray
    modes: np.ndarray
    units: np.ndarray
    sources: np.ndarray
    scales: np.ndarray
    rawFixed: np.ndarray
    errorCodes: np.ndarray
    errorReasons: np.ndarray
    pga: np.ndarray
    pgaBypass: np.ndarray
    generations: np.ndarray
    requestIds: np.ndarray
    rowModes: np.ndarray
    rowUnits: np.ndarray
    rowScales: np.ndarray
    connectionGenerations: np.ndarray
    bootIds: np.ndarray
    deviceTimestampUs: np.ndarray
    hostWallTimes: np.ndarray
    hostMonotonicNs: np.ndarray
    rowsGenerations: np.ndarray
    rowsRequestIds: np.ndarray
    modeGenerations: np.ndarray
    modeRequestIds: np.ndarray
    profileGenerations: np.ndarray
    profileRequestIds: np.ndarray
    wireProfiles: np.ndarray
    revision: int
    railValid: np.ndarray
    railFresh: np.ndarray
    railAge: np.ndarray
    avddUv: np.ndarray
    avssUv: np.ndarray
    railSpanUv: np.ndarray
    railBootIds: np.ndarray
    railSources: np.ndarray
    railReasons: np.ndarray
    firmwareSessions: np.ndarray
    configRevisions: np.ndarray
    boundarySeqs: np.ndarray
    ownerTokens: np.ndarray


class _StringInterner:
    """Bounded string interning table keeping "" at index 0."""

    def __init__(self) -> None:
        self.items: list[str] = [""]
        self._lookup: dict[str, int] = {"": 0}

    def intern(self, text: str) -> int:
        clean = str(text or "")
        idx = self._lookup.get(clean)
        if idx is not None:
            return idx
        idx = len(self.items)
        self.items.append(clean)
        self._lookup[clean] = idx
        return idx

    def lookup(self, idx: int) -> str:
        index = int(idx)
        return self.items[index] if 0 <= index < len(self.items) else ""

    def clear(self) -> None:
        self.items = [""]
        self._lookup = {"": 0}


class MatrixHistoryStore:
    def __init__(self, capacity_frames: int = 18_000):
        self._lock = threading.RLock()
        self.capacity = max(1, int(capacity_frames))
        self.seq = np.full(self.capacity, -1, dtype=np.int64)
        self.timeSeconds = np.full(self.capacity, np.nan, dtype=np.float64)
        self.values = np.full((self.capacity, 64), np.nan, dtype=np.float64)
        self.valid = np.zeros((self.capacity, 64), dtype=bool)
        self.fresh = np.zeros((self.capacity, 64), dtype=bool)
        self.expected = np.zeros((self.capacity, 64), dtype=bool)
        self.acquired = np.zeros((self.capacity, 64), dtype=bool)
        self.expectedKnown = np.zeros((self.capacity, 64), dtype=bool)
        self.acquiredKnown = np.zeros((self.capacity, 64), dtype=bool)
        self.freshKnown = np.zeros((self.capacity, 64), dtype=bool)
        self.error = np.zeros((self.capacity, 64), dtype=bool)
        self.rows = np.zeros(self.capacity, dtype=np.int16)
        self._modeInterner = _StringInterner()
        self._unitInterner = _StringInterner()
        self._sourceInterner = _StringInterner()
        self._reasonInterner = _StringInterner()
        self._railSourceInterner = _StringInterner()
        self._railReasonInterner = _StringInterner()
        self._sessionInterner = _StringInterner()
        self._ownerInterner = _StringInterner()
        self._wireProfileInterner = _StringInterner()
        self._modeIds = np.zeros(self.capacity, dtype=np.uint16)
        self._unitIds = np.zeros(self.capacity, dtype=np.uint16)
        self._sourceIds = np.zeros(self.capacity, dtype=np.uint16)
        self.scales = np.full(self.capacity, -6, dtype=np.int16)
        self.rawFixed = np.full((self.capacity, 64), np.nan, dtype=np.float64)
        self.errorCodes = np.full((self.capacity, 64), -1, dtype=np.int16)
        self._errorReasonIds = np.zeros((self.capacity, 64), dtype=np.uint16)
        self.pga = np.full((self.capacity, 64), -1, dtype=np.int16)
        self.pgaBypass = np.zeros((self.capacity, 64), dtype=bool)
        self.generations = np.full(self.capacity, -1, dtype=np.int64)
        self.requestIds = np.full(self.capacity, -1, dtype=np.int64)
        self.rowModes = np.full((self.capacity, 8), "CAP", dtype="U4")
        self.rowUnits = np.full((self.capacity, 8), "pF", dtype="U8")
        self.rowScales = np.full((self.capacity, 8), -6, dtype=np.int16)
        self.connectionGenerations = np.zeros(self.capacity, dtype=np.int32)
        self.bootIds = np.full(self.capacity, -1, dtype=np.int64)
        self.deviceTimestampUs = np.full(self.capacity, -1, dtype=object)
        self.hostWallTimes = np.full(self.capacity, np.nan, dtype=np.float64)
        self.hostMonotonicNs = np.full(self.capacity, -1, dtype=np.int64)
        self.rowsGenerations = np.full(self.capacity, -1, dtype=np.int64)
        self.rowsRequestIds = np.full(self.capacity, -1, dtype=np.int64)
        self.modeGenerations = np.full(self.capacity, -1, dtype=np.int64)
        self.modeRequestIds = np.full(self.capacity, -1, dtype=np.int64)
        self.profileGenerations = np.full(self.capacity, -1, dtype=np.int64)
        self.profileRequestIds = np.full(self.capacity, -1, dtype=np.int64)
        self._wireProfileIds = np.zeros(self.capacity, dtype=np.uint16)
        self.railValid = np.zeros(self.capacity, dtype=bool)
        self.railFresh = np.zeros(self.capacity, dtype=bool)
        self.railAge = np.full(self.capacity, -1, dtype=np.int64)
        self.avddUv = np.full(self.capacity, -1, dtype=np.int64)
        self.avssUv = np.full(self.capacity, _SIGNED_INT_MISSING, dtype=np.int64)
        self.railSpanUv = np.full(self.capacity, -1, dtype=np.int64)
        self.railBootIds = np.full(self.capacity, -1, dtype=np.int64)
        self._railSourceIds = np.zeros(self.capacity, dtype=np.uint16)
        self._railReasonIds = np.zeros(self.capacity, dtype=np.uint16)
        self._firmwareSessionIds = np.zeros(self.capacity, dtype=np.uint16)
        self._ownerTokenIds = np.zeros(self.capacity, dtype=np.uint16)
        self.configRevisions = np.full(self.capacity, -1, dtype=np.int64)
        self.boundarySeqs = np.full(self.capacity, -1, dtype=np.int64)
        self.writeIndex = 0
        self.frameCount = 0
        self.totalFrames = 0
        self.overwrites = 0
        self.revision = 0

    def mode_for_frame(self, index: int) -> str:
        return self._modeInterner.lookup(int(self._modeIds[index])) or "CAP"

    def unit_for_frame(self, index: int) -> str:
        return self._unitInterner.lookup(int(self._unitIds[index]))

    def source_for_frame(self, index: int) -> str:
        return self._sourceInterner.lookup(int(self._sourceIds[index]))

    def wire_profile_for_frame(self, index: int) -> str:
        return self._wireProfileInterner.lookup(int(self._wireProfileIds[index]))

    def rail_source_for_frame(self, index: int) -> str:
        return self._railSourceInterner.lookup(int(self._railSourceIds[index]))

    def rail_reason_for_frame(self, index: int) -> str:
        return self._railReasonInterner.lookup(int(self._railReasonIds[index]))

    def firmware_session_for_frame(self, index: int) -> str:
        return self._sessionInterner.lookup(int(self._firmwareSessionIds[index]))

    def owner_token_for_frame(self, index: int) -> str:
        return self._ownerInterner.lookup(int(self._ownerTokenIds[index]))

    def error_reasons_for_frame(self, index: int) -> list[str]:
        row_ids = self._errorReasonIds[index, :]
        return [self._reasonInterner.lookup(int(item)) for item in row_ids]

    @property
    def modes(self) -> np.ndarray:
        """Lazy compatibility view over interned frame mode strings."""

        return np.asarray([self.mode_for_frame(i) for i in range(self.capacity)], dtype="U8")

    @property
    def units(self) -> np.ndarray:
        return np.asarray([self.unit_for_frame(i) for i in range(self.capacity)], dtype="U8")

    @property
    def sources(self) -> np.ndarray:
        return np.asarray([self.source_for_frame(i) for i in range(self.capacity)], dtype="U32")

    @property
    def wireProfiles(self) -> np.ndarray:
        return np.asarray([self.wire_profile_for_frame(i) for i in range(self.capacity)], dtype="U8")

    @property
    def railSource(self) -> np.ndarray:
        return np.asarray([self.rail_source_for_frame(i) for i in range(self.capacity)], dtype="U32")

    @property
    def railReason(self) -> np.ndarray:
        return np.asarray([self.rail_reason_for_frame(i) for i in range(self.capacity)], dtype=object)

    def nbytes_estimate(self) -> int:
        total = 0
        for value in self.__dict__.values():
            if isinstance(value, np.ndarray):
                total += int(value.nbytes)
        return total

    def append(
        self,
        seq: int,
        time_seconds: float,
        values: np.ndarray,
        valid: np.ndarray,
        rows: int,
        *,
        mode: str = "CAP",
        unit: str = "pF",
        source: str = "",
        scale: int = -6,
        fresh: np.ndarray | None = None,
        expected: np.ndarray | None = None,
        acquired: np.ndarray | None = None,
        expected_known: np.ndarray | bool | None = None,
        acquired_known: np.ndarray | bool | None = None,
        fresh_known: np.ndarray | bool | None = None,
        error: np.ndarray | None = None,
        raw_fixed: np.ndarray | None = None,
        error_codes: np.ndarray | None = None,
        error_reasons: np.ndarray | None = None,
        pga: np.ndarray | None = None,
        pga_bypass: np.ndarray | None = None,
        generation: int | None = None,
        request_id: int | None = None,
        row_modes: tuple[str, ...] | None = None,
        row_units: tuple[str, ...] | None = None,
        row_scales: tuple[int, ...] | None = None,
        connection_generation: int = 0,
        boot_id: int | None = None,
        device_timestamp_us: int | None = None,
        host_wall_time: float | None = None,
        host_monotonic_ns: int | None = None,
        rows_generation: int | None = None,
        rows_request_id: int | None = None,
        mode_generation: int | None = None,
        mode_request_id: int | None = None,
        profile_generation: int | None = None,
        profile_request_id: int | None = None,
        wire_profile: str | None = None,
        rail_valid: bool = False,
        rail_fresh: bool = False,
        rail_age: int | None = None,
        avdd_uv: int | None = None,
        avss_uv: int | None = None,
        rail_span_uv: int | None = None,
        rail_boot_id: int | None = None,
        rail_source: str = "",
        rail_reason: str = "",
        firmware_session: str = "",
        config_revision: int | None = None,
        boundary_seq: int | None = None,
        owner_token: str = "",
    ) -> None:
        with self._lock:
            if self.frameCount == self.capacity:
                self.overwrites += 1
            index = self.writeIndex
            self.seq[index] = int(seq)
            self.timeSeconds[index] = float(time_seconds)
            self.values[index, :] = np.asarray(values, dtype=np.float64).reshape(64)
            self.valid[index, :] = np.asarray(valid, dtype=bool).reshape(64)
            self.fresh[index, :] = np.asarray(fresh, dtype=bool).reshape(64) if fresh is not None else False
            self.expected[index, :] = np.asarray(expected, dtype=bool).reshape(64) if expected is not None else False
            self.acquired[index, :] = np.asarray(acquired, dtype=bool).reshape(64) if acquired is not None else False
            self.expectedKnown[index, :] = _known_mask(expected_known, expected is not None)
            self.acquiredKnown[index, :] = _known_mask(acquired_known, acquired is not None)
            self.freshKnown[index, :] = _known_mask(fresh_known, fresh is not None)
            self.error[index, :] = np.asarray(error, dtype=bool).reshape(64) if error is not None else False
            self.rows[index] = int(rows)
            self._modeIds[index] = self._modeInterner.intern(str(mode).upper())
            self._unitIds[index] = self._unitInterner.intern(str(unit))
            self._sourceIds[index] = self._sourceInterner.intern(str(source))
            self.scales[index] = int(scale)
            self.rawFixed[index, :] = (
                np.asarray(raw_fixed, dtype=np.float64).reshape(64) if raw_fixed is not None else np.nan
            )
            self.errorCodes[index, :] = (
                np.asarray(error_codes, dtype=np.int16).reshape(64) if error_codes is not None else -1
            )
            if error_reasons is not None:
                flat_reasons = np.asarray(error_reasons, dtype=object).reshape(64)
                self._errorReasonIds[index, :] = [
                    self._reasonInterner.intern(str(item) if item is not None else "") for item in flat_reasons
                ]
            else:
                self._errorReasonIds[index, :] = 0
            self.pga[index, :] = np.asarray(pga, dtype=np.int16).reshape(64) if pga is not None else -1
            self.pgaBypass[index, :] = (
                np.asarray(pga_bypass, dtype=bool).reshape(64) if pga_bypass is not None else False
            )
            self.generations[index] = -1 if generation is None else int(generation)
            self.requestIds[index] = -1 if request_id is None else int(request_id)
            self.rowModes[index, :] = tuple(row_modes) if row_modes is not None else (str(mode).upper(),) * 8
            self.rowUnits[index, :] = tuple(row_units) if row_units is not None else (str(unit),) * 8
            self.rowScales[index, :] = tuple(row_scales) if row_scales is not None else (int(scale),) * 8
            self.connectionGenerations[index] = int(connection_generation)
            self.bootIds[index] = -1 if boot_id is None else int(boot_id)
            self.deviceTimestampUs[index] = -1 if device_timestamp_us is None else int(device_timestamp_us)
            self.hostWallTimes[index] = np.nan if host_wall_time is None else float(host_wall_time)
            self.hostMonotonicNs[index] = -1 if host_monotonic_ns is None else int(host_monotonic_ns)
            self.rowsGenerations[index] = -1 if rows_generation is None else int(rows_generation)
            self.rowsRequestIds[index] = -1 if rows_request_id is None else int(rows_request_id)
            self.modeGenerations[index] = -1 if mode_generation is None else int(mode_generation)
            self.modeRequestIds[index] = -1 if mode_request_id is None else int(mode_request_id)
            self.profileGenerations[index] = -1 if profile_generation is None else int(profile_generation)
            self.profileRequestIds[index] = -1 if profile_request_id is None else int(profile_request_id)
            self._wireProfileIds[index] = self._wireProfileInterner.intern(str(wire_profile or ""))
            self.railValid[index] = bool(rail_valid)
            self.railFresh[index] = bool(rail_fresh)
            self.railAge[index] = -1 if rail_age is None else int(rail_age)
            self.avddUv[index] = -1 if avdd_uv is None else int(avdd_uv)
            self.avssUv[index] = _SIGNED_INT_MISSING if avss_uv is None else int(avss_uv)
            self.railSpanUv[index] = -1 if rail_span_uv is None else int(rail_span_uv)
            self.railBootIds[index] = -1 if rail_boot_id is None else (
                -1 if boot_id is None else int(boot_id)
            ) if rail_boot_id is None else int(rail_boot_id)
            self._railSourceIds[index] = self._railSourceInterner.intern(str(rail_source))
            self._railReasonIds[index] = self._railReasonInterner.intern(str(rail_reason))
            self._firmwareSessionIds[index] = self._sessionInterner.intern(str(firmware_session))
            self._ownerTokenIds[index] = self._ownerInterner.intern(str(owner_token))
            self.configRevisions[index] = -1 if config_revision is None else int(config_revision)
            self.boundarySeqs[index] = -1 if boundary_seq is None else int(boundary_seq)
            self.writeIndex = (self.writeIndex + 1) % self.capacity
            self.frameCount = min(self.frameCount + 1, self.capacity)
            self.totalFrames += 1
            self.revision += 1

    def ordered_indices(self) -> np.ndarray:
        with self._lock:
            if self.frameCount < self.capacity:
                return np.arange(self.frameCount, dtype=np.int64)
            return np.concatenate(
                (
                    np.arange(self.writeIndex, self.capacity, dtype=np.int64),
                    np.arange(0, self.writeIndex, dtype=np.int64),
                )
            )

    def slice(
        self,
        cell_indices: list[int],
        window_seconds: float | None = None,
        latest_n: int | None = None,
        measurement_mode: str | None = None,
    ) -> HistorySlice:
        with self._lock:
            indices = self.ordered_indices()
            if latest_n is not None and latest_n > 0:
                indices = indices[-int(latest_n) :]
            elif window_seconds is not None and indices.size:
                latest = self.timeSeconds[indices][-1]
                indices = indices[self.timeSeconds[indices] >= latest - float(window_seconds)]
            values = self.values[np.ix_(indices, cell_indices)].copy()
            valid = self.valid[np.ix_(indices, cell_indices)].copy()
            fresh = self.fresh[np.ix_(indices, cell_indices)].copy()
            expected = self.expected[np.ix_(indices, cell_indices)].copy()
            acquired = self.acquired[np.ix_(indices, cell_indices)].copy()
            expected_known = self.expectedKnown[np.ix_(indices, cell_indices)].copy()
            acquired_known = self.acquiredKnown[np.ix_(indices, cell_indices)].copy()
            fresh_known = self.freshKnown[np.ix_(indices, cell_indices)].copy()
            error = self.error[np.ix_(indices, cell_indices)].copy()
            raw_fixed = self.rawFixed[np.ix_(indices, cell_indices)].copy()
            error_codes = self.errorCodes[np.ix_(indices, cell_indices)].copy()
            reason_ids = self._errorReasonIds[np.ix_(indices, cell_indices)]
            error_reasons = np.asarray(
                [[self._reasonInterner.lookup(int(rid)) for rid in row] for row in reason_ids],
                dtype=object,
            ).reshape(len(indices), len(cell_indices))
            pga = self.pga[np.ix_(indices, cell_indices)].copy()
            pga_bypass = self.pgaBypass[np.ix_(indices, cell_indices)].copy()
            if measurement_mode is not None:
                selected_rows = np.asarray([int(cell_index) // 8 for cell_index in cell_indices], dtype=np.int64)
                mode_match = self.rowModes[np.ix_(indices, selected_rows)] == str(measurement_mode).upper()
                values[~mode_match] = np.nan
                valid[~mode_match] = False
                fresh[~mode_match] = False
                expected[~mode_match] = False
                acquired[~mode_match] = False
                error[~mode_match] = False
                raw_fixed[~mode_match] = np.nan
                error_codes[~mode_match] = -1
                error_reasons[~mode_match] = ""
                pga[~mode_match] = -1
                pga_bypass[~mode_match] = False
            return HistorySlice(
                seq=self.seq[indices].copy(),
                timeSeconds=self.timeSeconds[indices].copy(),
                values=values,
                valid=valid,
                fresh=fresh,
                expected=expected,
                acquired=acquired,
                expectedKnown=expected_known,
                acquiredKnown=acquired_known,
                freshKnown=fresh_known,
                error=error,
                rows=self.rows[indices].copy(),
                modes=np.asarray([self.mode_for_frame(int(i)) for i in indices], dtype="U8"),
                units=np.asarray([self.unit_for_frame(int(i)) for i in indices], dtype="U8"),
                sources=np.asarray([self.source_for_frame(int(i)) for i in indices], dtype="U16"),
                scales=self.scales[indices].copy(),
                rawFixed=raw_fixed,
                errorCodes=error_codes,
                errorReasons=error_reasons,
                pga=pga,
                pgaBypass=pga_bypass,
                generations=self.generations[indices].copy(),
                requestIds=self.requestIds[indices].copy(),
                rowModes=self.rowModes[indices, :].copy(),
                rowUnits=self.rowUnits[indices, :].copy(),
                rowScales=self.rowScales[indices, :].copy(),
                connectionGenerations=self.connectionGenerations[indices].astype(np.int64, copy=True),
                bootIds=self.bootIds[indices].copy(),
                deviceTimestampUs=self.deviceTimestampUs[indices].copy(),
                hostWallTimes=self.hostWallTimes[indices].copy(),
                hostMonotonicNs=self.hostMonotonicNs[indices].copy(),
                rowsGenerations=self.rowsGenerations[indices].copy(),
                rowsRequestIds=self.rowsRequestIds[indices].copy(),
                modeGenerations=self.modeGenerations[indices].copy(),
                modeRequestIds=self.modeRequestIds[indices].copy(),
                profileGenerations=self.profileGenerations[indices].copy(),
                profileRequestIds=self.profileRequestIds[indices].copy(),
                wireProfiles=np.asarray([self.wire_profile_for_frame(int(i)) for i in indices], dtype="U8"),
                revision=self.revision,
                railValid=self.railValid[indices].copy(),
                railFresh=self.railFresh[indices].copy(),
                railAge=self.railAge[indices].copy(),
                avddUv=self.avddUv[indices].copy(),
                avssUv=self.avssUv[indices].copy(),
                railSpanUv=self.railSpanUv[indices].copy(),
                railBootIds=self.railBootIds[indices].copy(),
                railSources=np.asarray([self.rail_source_for_frame(int(i)) for i in indices], dtype="U32"),
                railReasons=np.asarray([self.rail_reason_for_frame(int(i)) for i in indices], dtype=object),
                firmwareSessions=np.asarray([self.firmware_session_for_frame(int(i)) for i in indices], dtype="U16"),
                configRevisions=self.configRevisions[indices].copy(),
                boundarySeqs=self.boundarySeqs[indices].copy(),
                ownerTokens=np.asarray([self.owner_token_for_frame(int(i)) for i in indices], dtype="U32"),
            )

    def clear(self) -> None:
        with self._lock:
            self.seq.fill(-1)
            self.timeSeconds.fill(np.nan)
            self.values.fill(np.nan)
            self.valid.fill(False)
            self.fresh.fill(False)
            self.expected.fill(False)
            self.acquired.fill(False)
            self.expectedKnown.fill(False)
            self.acquiredKnown.fill(False)
            self.freshKnown.fill(False)
            self.error.fill(False)
            self.rows.fill(0)
            self._modeIds.fill(0)
            self._unitIds.fill(0)
            self._sourceIds.fill(0)
            self.scales.fill(-6)
            self.rawFixed.fill(np.nan)
            self.errorCodes.fill(-1)
            self._errorReasonIds.fill(0)
            self.pga.fill(-1)
            self.pgaBypass.fill(False)
            self.generations.fill(-1)
            self.requestIds.fill(-1)
            self.rowModes.fill("CAP")
            self.rowUnits.fill("pF")
            self.rowScales.fill(-6)
            self.connectionGenerations.fill(0)
            self.bootIds.fill(-1)
            self.deviceTimestampUs.fill(-1)
            self.hostWallTimes.fill(np.nan)
            self.hostMonotonicNs.fill(-1)
            self.rowsGenerations.fill(-1)
            self.rowsRequestIds.fill(-1)
            self.modeGenerations.fill(-1)
            self.modeRequestIds.fill(-1)
            self.profileGenerations.fill(-1)
            self.profileRequestIds.fill(-1)
            self._wireProfileIds.fill(0)
            self.railValid.fill(False)
            self.railFresh.fill(False)
            self.railAge.fill(-1)
            self.avddUv.fill(-1)
            self.avssUv.fill(_SIGNED_INT_MISSING)
            self.railSpanUv.fill(-1)
            self.railBootIds.fill(-1)
            self._railSourceIds.fill(0)
            self._railReasonIds.fill(0)
            self._firmwareSessionIds.fill(0)
            self._ownerTokenIds.fill(0)
            self.configRevisions.fill(-1)
            self.boundarySeqs.fill(-1)
            self._modeInterner.clear()
            self._unitInterner.clear()
            self._sourceInterner.clear()
            self._reasonInterner.clear()
            self._railSourceInterner.clear()
            self._railReasonInterner.clear()
            self._sessionInterner.clear()
            self._ownerInterner.clear()
            self._wireProfileInterner.clear()
            self.writeIndex = 0
            self.frameCount = 0
            self.totalFrames = 0
            self.revision += 1


def _known_mask(value: np.ndarray | bool | None, default: bool) -> np.ndarray:
    if value is None:
        return np.full(64, bool(default), dtype=bool)
    if isinstance(value, (bool, np.bool_)):
        return np.full(64, bool(value), dtype=bool)
    return np.asarray(value, dtype=bool).reshape(64)
