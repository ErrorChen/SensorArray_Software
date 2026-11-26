from __future__ import annotations

import re
from dataclasses import dataclass, field

import numpy as np

from sensorarray_app.domain.capacitance import fixed_to_pf, valid_mask_from_fixed
from sensorarray_app.domain.config_identity import FrameIdentity
from sensorarray_app.domain.models import CapacitanceFrame, LogRecord, ParserErrorEvent, TransportEnvelope
from sensorarray_app.protocol.crc import crc32_reflected
from sensorarray_app.protocol.wire_validation import (
    U32_MAX,
    U64_MAX,
    WireError,
    cap_fixed,
    field_int,
    hex_mask,
    optional_hex2,
    parse_bad_tuple,
    parse_header_identity,
    strict_fields,
    verify_trailer_identity,
)

HEADER_RE = re.compile(r"^C,")
DATA_RE = re.compile(r"^D(\d+),(?![A-Za-z][A-Za-z0-9_]*=)")
TRAILER_RE = re.compile(r"^K,")
MAX_D_VALUES = 16
MAX_LINE_BYTES = 4096
PENDING_TIMEOUT_NS = 2_000_000_000


@dataclass
class CapAsciiStats:
    frames: int = 0
    rejects: int = 0
    crcFailures: int = 0
    sequenceGaps: int = 0
    duplicateD: int = 0
    missingD: int = 0
    extraD: int = 0
    shortData: int = 0
    extraData: int = 0
    headerMismatch: int = 0
    pendingTimeouts: int = 0
    strictAsciiFailures: int = 0
    lastSeq: int | None = None
    lastReject: str = ""


@dataclass
class _PendingFrame:
    headerLine: str
    headerBytes: bytes
    fields: dict[str, str]
    seq: int
    timestampUs: int
    rows: int
    cells: int
    generation: int
    requestId: int
    rowFreshMask: int
    primaryFreshMask: int
    secondaryFreshMask: int
    expectedMask: int
    acquiredMask: int
    badStaleCount: int
    badMixedCount: int
    badInvalidCount: int
    expectedDataLines: int
    startMonotonicNs: int
    identity: FrameIdentity | None = None
    dataLines: dict[int, bytes] = field(default_factory=dict)
    valuesByLine: dict[int, list[int]] = field(default_factory=dict)

    def payload_bytes(self) -> bytes:
        data = bytearray(self.headerBytes)
        for index in sorted(self.dataLines):
            data.extend(self.dataLines[index])
        return bytes(data)


class CapAsciiParser:
    name = "Firmware8045CapAsciiProtocol"

    def __init__(self, circuit_offset_pf: float = 33.0, *, require_identity: bool = False):
        self.circuit_offset_pf = float(circuit_offset_pf)
        self.require_identity = bool(require_identity)
        self._line_buffer = bytearray()
        self._pending: _PendingFrame | None = None
        self.stats = CapAsciiStats()

    @property
    def hasPendingFrame(self) -> bool:
        return self._pending is not None

    def feed(self, envelope: TransportEnvelope) -> list[CapacitanceFrame | LogRecord | ParserErrorEvent]:
        events: list[CapacitanceFrame | LogRecord | ParserErrorEvent] = []
        self._line_buffer.extend(envelope.rawPayload)
        if len(self._line_buffer) > MAX_LINE_BYTES * 8 and b"\n" not in self._line_buffer:
            self._line_buffer.clear()
            return [self._reject_or_pending("line_too_long", "unterminated CAP line exceeded buffer limit", envelope, b"")]
        while True:
            newline = self._line_buffer.find(b"\n")
            if newline < 0:
                break
            raw_line = bytes(self._line_buffer[: newline + 1])
            del self._line_buffer[: newline + 1]
            if len(raw_line) > MAX_LINE_BYTES:
                events.append(self._reject_or_pending("line_too_long", "CAP line exceeded 4096 bytes", envelope, raw_line[:256]))
                continue
            events.extend(self.feed_line(raw_line, envelope))
        events.extend(self.check_timeout(envelope.receivedMonotonicNs, envelope))
        return events

    def feed_line(self, raw_line: bytes, envelope: TransportEnvelope) -> list[CapacitanceFrame | LogRecord | ParserErrorEvent]:
        try:
            line = raw_line.rstrip(b"\r\n").decode("ascii", errors="strict")
        except UnicodeDecodeError:
            self.stats.strictAsciiFailures += 1
            return [self._reject_or_pending("strict_ascii", "non-ASCII byte in C/D/K stream", envelope, raw_line)]

        if HEADER_RE.match(line):
            events: list[CapacitanceFrame | LogRecord | ParserErrorEvent] = []
            if self._pending is not None:
                events.append(self._reject_pending("duplicate_c", "new C header before pending K", envelope, raw_line))
            pending_or_error = self._parse_header(line, _crc_line_bytes(raw_line), envelope)
            if isinstance(pending_or_error, ParserErrorEvent):
                events.append(pending_or_error)
            else:
                self._pending = pending_or_error
            return events

        if DATA_RE.match(line):
            if self._pending is None:
                return [self._reject("orphan_d", "D line without C header", envelope, raw_line)]
            return self._parse_data(line, raw_line, envelope)

        if TRAILER_RE.match(line):
            if self._pending is None:
                return [self._reject("orphan_k", "K line without C header", envelope, raw_line)]
            return self._parse_trailer(line, raw_line, envelope)

        return [self._log_record(line, envelope)]

    def check_timeout(
        self,
        now_monotonic_ns: int,
        envelope: TransportEnvelope | None = None,
    ) -> list[ParserErrorEvent]:
        if self._pending is None:
            return []
        if now_monotonic_ns - self._pending.startMonotonicNs < PENDING_TIMEOUT_NS:
            return []
        self.stats.pendingTimeouts += 1
        dummy = envelope or TransportEnvelope(
            source="host",
            channel="host",
            deviceId="",
            sessionGeneration=0,
            receivedMonotonicNs=now_monotonic_ns,
            receivedWallTime=0.0,
            rawPayload=b"",
        )
        return [self._reject_pending("pending_timeout", "C/D/K pending frame timed out", dummy)]

    def abort_pending(self, reason: str, detail: str, envelope: TransportEnvelope) -> list[ParserErrorEvent]:
        if self._pending is None:
            return []
        return [self._reject_pending(reason, detail, envelope)]

    def reset(self) -> None:
        self._line_buffer.clear()
        self._pending = None

    def _parse_header(self, line: str, raw_line: bytes, envelope: TransportEnvelope) -> _PendingFrame | ParserErrorEvent:
        try:
            fields = strict_fields(line)
            rows = field_int(fields, "rows", 1, 8)
            cells = field_int(fields, "cells", 1, 64)
            n = field_int(fields, "n", 1, 64)
            seq = field_int(fields, "seq", 0, U32_MAX)
            timestamp_us = field_int(fields, "ts", 0, U64_MAX)
            gen = field_int(fields, "gen", 0, U32_MAX)
            rid = field_int(fields, "rid", 0, U32_MAX)
            expected_mask = hex_mask(fields, "expected", 16)
            acquired_mask = hex_mask(fields, "acquired", 16)
            if fields.get("fmt") != "pf6":
                raise WireError("header_format_mismatch", "CAP fmt must be pf6")
            row_fresh = optional_hex2(fields, "rf")
            primary_fresh = optional_hex2(fields, "pf")
            secondary_fresh = optional_hex2(fields, "sf")
            bad = parse_bad_tuple(fields.get("bad", "")) if "bad" in fields else (0, 0, 0)
            if "bad" not in fields:
                raise WireError("missing_field", "missing field bad")
            identity = parse_header_identity(
                fields,
                kind="C",
                legacy_generation=gen,
                legacy_request_id=rid,
            )
            if self.require_identity and identity is None:
                raise WireError("identity_required", "v2 protocol requires C header identity extension")
        except WireError as exc:
            reason = "bad_header" if exc.reason in {"missing_field", "bad_integer", "integer_range", "bad_mask", "bad_token", "duplicate_field"} else exc.reason
            return self._reject(reason, exc.detail, envelope, raw_line)
        except ValueError as exc:
            return self._reject("bad_header", f"invalid C header fields: {exc}", envelope, raw_line)

        if cells != rows * 8:
            return self._reject("bad_cells", f"cells {cells} != rows*8 {rows * 8}", envelope, raw_line)
        if n != cells:
            return self._reject("bad_n", f"n {n} != cells {cells}", envelope, raw_line)
        active_bits = (1 << cells) - 1 if cells < 64 else (1 << 64) - 1
        if expected_mask & ~active_bits or acquired_mask & ~active_bits:
            return self._reject("mask_out_of_range", "CAP expected/acquired contains inactive cell bits", envelope, raw_line)
        if acquired_mask & ~expected_mask:
            return self._reject("acquired_outside_expected", "CAP acquired must be a subset of expected", envelope, raw_line)
        row_bits = (1 << rows) - 1
        if any(mask & ~row_bits for mask in (row_fresh, primary_fresh, secondary_fresh)):
            return self._reject("fresh_mask_out_of_range", "CAP FDC freshness contains inactive row bits", envelope, raw_line)
        derived_fresh = 0
        for row_index in range(rows):
            row_bit = 1 << row_index
            if not row_fresh & row_bit:
                continue
            if primary_fresh & row_bit:
                derived_fresh |= 0x0F << (row_index * 8)
            if secondary_fresh & row_bit:
                derived_fresh |= 0xF0 << (row_index * 8)
        if derived_fresh & ~acquired_mask:
            return self._reject("fresh_outside_acquired", "CAP fresh cells must be acquired", envelope, raw_line)
        return _PendingFrame(
            headerLine=line,
            headerBytes=raw_line,
            fields=fields,
            seq=seq,
            timestampUs=timestamp_us,
            rows=rows,
            cells=cells,
            generation=gen,
            requestId=rid,
            rowFreshMask=row_fresh,
            primaryFreshMask=primary_fresh,
            secondaryFreshMask=secondary_fresh,
            expectedMask=expected_mask,
            acquiredMask=acquired_mask,
            badStaleCount=bad[0],
            badMixedCount=bad[1],
            badInvalidCount=bad[2],
            expectedDataLines=(cells + MAX_D_VALUES - 1) // MAX_D_VALUES,
            startMonotonicNs=envelope.receivedMonotonicNs,
            identity=identity,
        )

    def _parse_data(self, line: str, raw_line: bytes, envelope: TransportEnvelope) -> list[ParserErrorEvent]:
        assert self._pending is not None
        match = DATA_RE.match(line)
        if match is None:
            return [self._reject_pending("bad_d", "invalid D prefix", envelope, raw_line)]
        try:
            index = int(match.group(1))
        except ValueError:
            return [self._reject_pending("bad_d", "invalid D index", envelope, raw_line)]
        expected_index = len(self._pending.dataLines)
        if index in self._pending.dataLines:
            self.stats.duplicateD += 1
            return [self._reject_pending("duplicate_d", f"duplicate D{index}", envelope, raw_line)]
        if index != expected_index:
            self.stats.missingD += 1
            return [self._reject_pending("missing_d", f"expected D{expected_index}, got D{index}", envelope, raw_line)]
        if index >= self._pending.expectedDataLines:
            self.stats.extraD += 1
            return [self._reject_pending("extra_d", f"unexpected D{index}", envelope, raw_line)]

        fields = line.split(",")[1:]
        try:
            values = [cap_fixed(item) for item in fields if item.strip() != ""]
        except WireError as exc:
            return [self._reject_pending("bad_d_value", f"invalid D value: {exc.detail}", envelope, raw_line)]
        is_last = index == self._pending.expectedDataLines - 1
        if len(values) > MAX_D_VALUES:
            self.stats.extraData += 1
            return [self._reject_pending("too_many_d_values", f"D{index} has {len(values)} values", envelope, raw_line)]
        if not is_last and len(values) != MAX_D_VALUES:
            self.stats.shortData += 1
            return [self._reject_pending("short_d_values", f"D{index} has {len(values)} values", envelope, raw_line)]
        self._pending.dataLines[index] = _crc_line_bytes(raw_line)
        self._pending.valuesByLine[index] = values
        return []

    def _parse_trailer(
        self,
        line: str,
        raw_line: bytes,
        envelope: TransportEnvelope,
    ) -> list[CapacitanceFrame | ParserErrorEvent]:
        assert self._pending is not None
        pending = self._pending
        try:
            fields = strict_fields(line)
            seq = field_int(fields, "seq", 0, U32_MAX)
            gen = field_int(fields, "gen", 0, U32_MAX)
            rid = field_int(fields, "rid", 0, U32_MAX)
            expected_crc = hex_mask(fields, "crc", 8)
            verify_trailer_identity(pending.identity, fields)
        except WireError as exc:
            reason = "bad_crc_width" if exc.reason == "bad_mask" else exc.reason
            return [self._reject_pending(reason, exc.detail, envelope, raw_line)]
        except ValueError as exc:
            return [self._reject_pending("bad_k", f"invalid K fields: {exc}", envelope, raw_line)]

        if seq != pending.seq or gen != pending.generation or rid != pending.requestId:
            self.stats.headerMismatch += 1
            return [self._reject_pending("k_mismatch", "K seq/gen/rid does not match C", envelope, raw_line)]
        if len(pending.dataLines) != pending.expectedDataLines:
            self.stats.missingD += 1
            return [self._reject_pending("missing_d", "not all D lines received before K", envelope, raw_line)]
        values = [value for index in sorted(pending.valuesByLine) for value in pending.valuesByLine[index]]
        if len(values) != pending.cells:
            if len(values) < pending.cells:
                self.stats.shortData += 1
                reason = "short_data"
            else:
                self.stats.extraData += 1
                reason = "extra_data"
            return [self._reject_pending(reason, f"collected {len(values)} values for {pending.cells} cells", envelope)]

        actual_crc = crc32_reflected(pending.payload_bytes())
        if actual_crc != expected_crc:
            self.stats.crcFailures += 1
            return [self._reject_pending("crc", f"crc 0x{expected_crc:08X} != computed 0x{actual_crc:08X}", envelope, raw_line)]

        raw_fixed, raw_pf, corrected_pf = fixed_to_pf(values, self.circuit_offset_pf)
        valid = valid_mask_from_fixed(raw_fixed)
        if int((~np.asarray(valid, dtype=bool)).sum()) != pending.badInvalidCount:
            return [self._reject_pending("bad_count_mismatch", "CAP bad invalid count disagrees with sentinel tokens", envelope)]
        boot_id = pending.identity.bootId if pending.identity is not None else envelope.bootId
        frame = CapacitanceFrame(
            seq=pending.seq,
            timestampUs=pending.timestampUs,
            rows=pending.rows,
            cells=pending.cells,
            generation=pending.generation,
            requestId=pending.requestId,
            rowFreshMask=pending.rowFreshMask,
            primaryFreshMask=pending.primaryFreshMask,
            secondaryFreshMask=pending.secondaryFreshMask,
            badStaleCount=pending.badStaleCount,
            badMixedCount=pending.badMixedCount,
            badInvalidCount=pending.badInvalidCount,
            rawFixedValues=raw_fixed,
            rawPfValues=raw_pf,
            correctedPfValues=corrected_pf,
            validMask=valid,
            sourceTransport=envelope.source,
            sessionGeneration=envelope.sessionGeneration,
            receivedTime=envelope.receivedWallTime,
            receivedMonotonicNs=envelope.receivedMonotonicNs,
            deviceId=envelope.deviceId,
            rawHeader=pending.headerLine,
            rawTrailer=line,
            expectedMask=_mask_array(pending.expectedMask, pending.cells),
            acquiredMask=_mask_array(pending.acquiredMask, pending.cells),
            acquisitionMasksKnown=True,
            connectionGeneration=envelope.connectionGeneration,
            bootId=boot_id,
            identity=pending.identity,
            ownerToken=envelope.ownerToken,
        )
        if self.stats.lastSeq is not None and pending.seq > self.stats.lastSeq + 1:
            self.stats.sequenceGaps += pending.seq - self.stats.lastSeq - 1
        self.stats.lastSeq = pending.seq
        self.stats.frames += 1
        self._pending = None
        return [frame]

    def _reject(self, reason: str, detail: str, envelope: TransportEnvelope, raw_line: bytes) -> ParserErrorEvent:
        self.stats.rejects += 1
        self.stats.lastReject = reason
        return ParserErrorEvent(
            source=envelope.source,
            channel=envelope.channel,
            reason=reason,
            detail=detail,
            sessionGeneration=envelope.sessionGeneration,
            rawText=_safe_ascii(raw_line),
        )

    def _reject_pending(
        self,
        reason: str,
        detail: str,
        envelope: TransportEnvelope,
        raw_line: bytes = b"",
    ) -> ParserErrorEvent:
        self._pending = None
        return self._reject(reason, detail, envelope, raw_line)

    def _reject_or_pending(
        self,
        reason: str,
        detail: str,
        envelope: TransportEnvelope,
        raw_line: bytes = b"",
    ) -> ParserErrorEvent:
        if self._pending is not None:
            return self._reject_pending(reason, detail, envelope, raw_line)
        return self._reject(reason, detail, envelope, raw_line)

    def _log_record(self, line: str, envelope: TransportEnvelope) -> LogRecord:
        tag = line.split(",", maxsplit=1)[0].strip() or "UNKNOWN"
        fields = _parse_key_values_lenient(line)
        severity = "error" if tag.startswith(("ERR", "ERROR")) else "warning" if tag.startswith(("WARN", "W")) else "info"
        return LogRecord(
            timestamp=envelope.receivedWallTime,
            monotonicTime=envelope.receivedMonotonicNs,
            source=envelope.source,
            channel=envelope.channel,
            tag=tag,
            severity=severity,
            rawText=line,
            parsedFields=fields,
            recognised=False,
            sessionGeneration=envelope.sessionGeneration,
            connectionGeneration=envelope.connectionGeneration,
            bootId=envelope.bootId,
            ownerToken=envelope.ownerToken,
        )


def _parse_key_values_lenient(line: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    for item in line.split(",")[1:]:
        text = item.strip()
        if "=" in text:
            key, value = text.split("=", maxsplit=1)
            fields[key.strip()] = value.strip()
    return fields


def _mask_array(mask: int, cells: int) -> np.ndarray:
    return np.asarray([bool((mask >> index) & 1) for index in range(cells)], dtype=bool)


def _safe_ascii(raw_line: bytes) -> str:
    clipped = raw_line[:512]
    try:
        return clipped.decode("ascii", errors="strict").rstrip("\r\n")
    except UnicodeDecodeError:
        return clipped.hex(" ")


def _crc_line_bytes(raw_line: bytes) -> bytes:
    if raw_line.endswith(b"\r\n"):
        return raw_line[:-2] + b"\n"
    return raw_line
