from __future__ import annotations

import time
from dataclasses import dataclass, field

from sensorarray_app.domain.models import (
    CapacitanceFrame,
    DomainEvent,
    LogRecord,
    MeasurementFrame,
    MixedMeasurementFrame,
    ParserErrorEvent,
    TransportEnvelope,
)
from sensorarray_app.protocol.ble_fragments import BleFragmentReassembler, normalize_ble_channel
from sensorarray_app.protocol.cap_ascii import CapAsciiParser
from sensorarray_app.protocol.legacy_binary_voltage import LegacyFastBinaryVoltageProtocol, MAGIC_BYTES
from sensorarray_app.protocol.legacy_matv import LegacyMatvProtocol
from sensorarray_app.protocol.log_protocol import TextLogProtocol
from sensorarray_app.protocol.measurement_ascii import MeasurementAsciiParser
from sensorarray_app.protocol.mixed_ascii import MixedMeasurementAsciiParser

MAX_TEXT_BUFFER_BYTES = 65_536
MAX_LINE_BYTES = 4096
MAX_STREAM_STATES = 32
MAX_DIAGNOSTIC_RAW_LEN = 512


@dataclass
class _StreamState:
    cap: CapAsciiParser
    measurement: MeasurementAsciiParser
    mixed: MixedMeasurementAsciiParser
    legacy_binary: LegacyFastBinaryVoltageProtocol = field(default_factory=LegacyFastBinaryVoltageProtocol)
    activeFrameType: str | None = None


class ProtocolRegistry:
    def __init__(self, circuit_offset_pf: float = 33.0):
        self.cap = CapAsciiParser(circuit_offset_pf=circuit_offset_pf)
        self.measurement = MeasurementAsciiParser()
        self.mixed = MixedMeasurementAsciiParser(circuitOffsetPf=circuit_offset_pf)
        self.legacy_binary = LegacyFastBinaryVoltageProtocol()
        self.legacy_matv = LegacyMatvProtocol()
        self.log_protocol = TextLogProtocol()
        self.ble_fragments = BleFragmentReassembler()
        self._require_identity = False
        self._text_buffers: dict[tuple[str, str, str, int], bytearray] = {}
        self._feed_count = 0
        self._cap_count = 0
        self._voltage_count = 0
        self._resistance_count = 0
        self._mixed_count = 0
        self._log_count = 0
        self._reject_count = 0
        self._streamStates: dict[tuple[str, str, str, int], _StreamState] = {}

    def set_require_identity(self, required: bool) -> None:
        flag = bool(required)
        self._require_identity = flag
        self.cap.require_identity = flag
        self.measurement.require_identity = flag
        self.mixed.require_identity = flag
        for state in self._streamStates.values():
            state.cap.require_identity = flag
            state.measurement.require_identity = flag
            state.mixed.require_identity = flag

    def reset_session(self) -> None:
        self.cap.reset()
        self.measurement.reset()
        self.mixed.reset()
        self.legacy_binary.reset()
        self.ble_fragments.reset()
        self._text_buffers.clear()
        self._streamStates.clear()
        self.set_require_identity(False)

    def reset_connection(self) -> None:
        self.reset_session()

    def check_timeouts(self, now_monotonic_ns: int) -> list[DomainEvent]:
        events: list[DomainEvent] = []
        self.ble_fragments.expire(now_monotonic_ns)
        for state in list(self._streamStates.values()):
            events.extend(state.cap.check_timeout(now_monotonic_ns))
            events.extend(state.measurement.check_timeout(now_monotonic_ns))
            events.extend(state.mixed.check_timeout(now_monotonic_ns))
            self._sync_active_frame_type(state)
        return events

    def feed(self, envelope: TransportEnvelope) -> list[DomainEvent]:
        normalized = _normalized_envelope(envelope)
        if _contains_g_fragment(normalized.rawPayload):
            events: list[DomainEvent] = []
            for channel, payload in self.ble_fragments.feed(
                normalized.channel,
                normalized.rawPayload,
                normalized.receivedMonotonicNs,
                owner_token=normalized.ownerToken,
                connection_generation=normalized.connectionGeneration,
            ):
                events.extend(self.feed(_replace_envelope(normalized, channel, payload)))
            return events
        return self._feed_routed(normalized)

    def _feed_routed(self, envelope: TransportEnvelope) -> list[DomainEvent]:
        self._feed_count += 1
        key = (envelope.ownerToken, envelope.source, envelope.channel, envelope.sessionGeneration)
        state = self._stream_state(key)
        if envelope.rawPayload.startswith(MAGIC_BYTES) or state.legacy_binary.has_active_magic(envelope.receivedMonotonicNs):
            binary_events = state.legacy_binary.feed(envelope)
            if binary_events or state.legacy_binary.has_active_magic(envelope.receivedMonotonicNs):
                return binary_events
        events = self._feed_text(envelope, key, state)
        self._count_events(events)
        events.extend(self._diagnostic_event(envelope))
        return events

    def _feed_text(
        self,
        envelope: TransportEnvelope,
        key: tuple[str, str, str, int],
        state: _StreamState,
    ) -> list[DomainEvent]:
        buffer = self._text_buffers.setdefault(key, bytearray())
        buffer.extend(envelope.rawPayload)
        events: list[DomainEvent] = []
        if len(buffer) > MAX_TEXT_BUFFER_BYTES and b"\n" not in buffer:
            discarded = bytes(buffer[:MAX_DIAGNOSTIC_RAW_LEN])
            buffer.clear()
            events.append(
                ParserErrorEvent(
                    source=envelope.source,
                    channel=envelope.channel,
                    reason="line_too_long",
                    detail="unterminated text stream exceeded buffer limit",
                    sessionGeneration=envelope.sessionGeneration,
                    rawText=discarded.decode("ascii", errors="replace"),
                )
            )
            return events

        while True:
            newline = buffer.find(b"\n")
            if newline < 0:
                break
            raw_line = bytes(buffer[: newline + 1])
            del buffer[: newline + 1]
            if len(raw_line) > MAX_LINE_BYTES:
                self._reset_active_frame(state)
                events.append(
                    ParserErrorEvent(
                        source=envelope.source,
                        channel=envelope.channel,
                        reason="line_too_long",
                        detail=f"line length {len(raw_line)} exceeded {MAX_LINE_BYTES} bytes",
                        sessionGeneration=envelope.sessionGeneration,
                        rawText=raw_line[:MAX_DIAGNOSTIC_RAW_LEN].decode("ascii", errors="replace").rstrip("\r\n"),
                    )
                )
                continue
            protocolEvents = self._feed_current_line(raw_line, envelope, state)
            self._sync_active_frame_type(state)
            for event in protocolEvents:
                if isinstance(event, LogRecord):
                    if event.tag == "WIRE_INTERLEAVE":
                        events.append(event)
                        continue
                    matv = self.legacy_matv.parse_line(event.rawText, envelope)
                    if matv is not None:
                        events.append(matv)
                    else:
                        events.extend(self.log_protocol.feed_line(event.rawText, envelope))
                else:
                    events.append(event)
        events.extend(state.cap.check_timeout(envelope.receivedMonotonicNs, envelope))
        events.extend(state.measurement.check_timeout(envelope.receivedMonotonicNs, envelope))
        events.extend(state.mixed.check_timeout(envelope.receivedMonotonicNs, envelope))
        self._sync_active_frame_type(state)
        return events

    def _sync_active_frame_type(self, state: _StreamState) -> None:
        if state.activeFrameType == "C" and not state.cap.hasPendingFrame:
            state.activeFrameType = None
        elif state.activeFrameType in {"V", "R"} and not state.measurement.hasPendingFrame:
            state.activeFrameType = None
        elif state.activeFrameType == "M" and not state.mixed.hasPendingFrame:
            state.activeFrameType = None

    def _stream_state(self, key: tuple[str, str, str, int]) -> _StreamState:
        state = self._streamStates.get(key)
        if state is None:
            while len(self._streamStates) >= MAX_STREAM_STATES:
                oldest_key = next(iter(self._streamStates))
                self._streamStates.pop(oldest_key, None)
                self._text_buffers.pop(oldest_key, None)
            if not self._streamStates:
                state = _StreamState(self.cap, self.measurement, self.mixed, self.legacy_binary)
            else:
                state = _StreamState(
                    CapAsciiParser(
                        circuit_offset_pf=self.cap.circuit_offset_pf,
                        require_identity=self._require_identity,
                    ),
                    MeasurementAsciiParser(require_identity=self._require_identity),
                    MixedMeasurementAsciiParser(
                        circuitOffsetPf=self.cap.circuit_offset_pf,
                        require_identity=self._require_identity,
                    ),
                )
            self._streamStates[key] = state
        state.cap.circuit_offset_pf = self.cap.circuit_offset_pf
        state.mixed.circuitOffsetPf = self.cap.circuit_offset_pf
        state.cap.require_identity = self._require_identity
        state.measurement.require_identity = self._require_identity
        state.mixed.require_identity = self._require_identity
        return state

    def _feed_current_line(
        self,
        rawLine: bytes,
        envelope: TransportEnvelope,
        state: _StreamState,
    ) -> list[CapacitanceFrame | MeasurementFrame | MixedMeasurementFrame | LogRecord | ParserErrorEvent]:
        try:
            line = rawLine.rstrip(b"\r\n").decode("ascii", errors="strict")
        except UnicodeDecodeError:
            if state.activeFrameType == "C":
                return state.cap.feed_line(rawLine, envelope)
            if state.activeFrameType in {"V", "R"}:
                return state.measurement.feed_line(rawLine, envelope)
            if state.activeFrameType == "M":
                return state.mixed.feed_line(rawLine, envelope)
            return [
                ParserErrorEvent(
                    source=envelope.source,
                    channel=envelope.channel,
                    reason="strict_ascii",
                    detail="non-ASCII text protocol line",
                    sessionGeneration=envelope.sessionGeneration,
                    rawText=rawLine[:MAX_DIAGNOSTIC_RAW_LEN].hex(" "),
                )
            ]

        embedded = _embedded_frame_header(line)
        if embedded is not None:
            offset, header = embedded
            active_frame = state.activeFrameType
            dropped_pending = _reset_active_frame(state)
            prefix = line[:offset]
            recovery = LogRecord(
                timestamp=envelope.receivedWallTime,
                monotonicTime=envelope.receivedMonotonicNs,
                source=envelope.source,
                channel=envelope.channel,
                tag="WIRE_INTERLEAVE",
                severity="warning",
                rawText=line[:MAX_DIAGNOSTIC_RAW_LEN],
                parsedFields={
                    "prefixTag": prefix.split(",", maxsplit=1)[0].strip() or "UNKNOWN",
                    "embeddedTag": header.split(",", maxsplit=1)[0],
                    "embeddedSeq": _field_value(header, "seq"),
                    "droppedPendingFrame": "1" if dropped_pending else "0",
                    "activeFrameType": active_frame or "NONE",
                    "prefixLength": str(len(prefix)),
                },
                recognised=True,
                sessionGeneration=envelope.sessionGeneration,
                ownerToken=envelope.ownerToken,
            )
            recovered_line = (header + "\n").encode("ascii")
            return [recovery, *self._feed_current_line(recovered_line, envelope, state)]

        tag = line.split(",", maxsplit=1)[0].strip()
        events: list[CapacitanceFrame | MeasurementFrame | MixedMeasurementFrame | LogRecord | ParserErrorEvent] = []
        if tag == "C":
            if state.activeFrameType in {"V", "R"}:
                events.extend(state.measurement.abort_pending("interrupted_frame", "C header interrupted pending V/R frame", envelope))
            if state.activeFrameType == "M":
                events.extend(state.mixed.abort_pending("interrupted_frame", "C header interrupted pending mixed frame", envelope))
            state.activeFrameType = "C"
            events.extend(state.cap.feed_line(rawLine, envelope))
            return events
        if tag in {"V", "R"}:
            if state.activeFrameType == "C":
                events.extend(state.cap.abort_pending("interrupted_frame", f"{tag} header interrupted pending C frame", envelope))
            if state.activeFrameType == "M":
                events.extend(state.mixed.abort_pending("interrupted_frame", f"{tag} header interrupted pending mixed frame", envelope))
            state.activeFrameType = tag
            events.extend(state.measurement.feed_line(rawLine, envelope))
            return events
        if tag == "M":
            if not _looks_like_mixed_header(line):
                return state.cap.feed_line(rawLine, envelope)
            if state.activeFrameType == "C":
                events.extend(state.cap.abort_pending("interrupted_frame", "M header interrupted pending C frame", envelope))
            if state.activeFrameType in {"V", "R"}:
                events.extend(state.measurement.abort_pending("interrupted_frame", "M header interrupted pending V/R frame", envelope))
            state.activeFrameType = "M"
            events.extend(state.mixed.feed_line(rawLine, envelope))
            return events
        if tag == "MR":
            return state.mixed.feed_line(rawLine, envelope)
        if tag.startswith("D") and tag[1:].isdigit():
            if state.activeFrameType in {"V", "R"}:
                return state.measurement.feed_line(rawLine, envelope)
            return state.cap.feed_line(rawLine, envelope)
        if tag.startswith("P") and tag[1:].isdigit():
            if state.activeFrameType in {"V", "R"}:
                return state.measurement.feed_line(rawLine, envelope)
            if tag == "P50" or state.activeFrameType == "C":
                return state.cap.feed_line(rawLine, envelope)
            return state.measurement.feed_line(rawLine, envelope)
        if tag == "K":
            activeFrameType = state.activeFrameType
            state.activeFrameType = None
            if activeFrameType in {"V", "R"}:
                return state.measurement.feed_line(rawLine, envelope)
            if activeFrameType == "M":
                return state.mixed.feed_line(rawLine, envelope)
            return state.cap.feed_line(rawLine, envelope)
        return state.cap.feed_line(rawLine, envelope)

    def _reset_active_frame(self, state: _StreamState) -> bool:
        return _reset_active_frame(state)

    def _count_events(self, events: list[DomainEvent]) -> None:
        for event in events:
            if isinstance(event, CapacitanceFrame):
                self._cap_count += 1
            elif isinstance(event, MeasurementFrame):
                if event.mode == "VOLT":
                    self._voltage_count += 1
                elif event.mode == "RES":
                    self._resistance_count += 1
            elif isinstance(event, MixedMeasurementFrame):
                self._mixed_count += 1
            elif isinstance(event, LogRecord):
                self._log_count += 1
            elif isinstance(event, ParserErrorEvent):
                self._reject_count += 1

    def _diagnostic_event(self, envelope: TransportEnvelope) -> list[LogRecord]:
        if self._feed_count % 50 != 0:
            return []
        raw_text = (
            f"PROTO50,src={envelope.source},ch={envelope.channel},"
            f"cap={self._cap_count},volt={self._voltage_count},res={self._resistance_count},"
            f"mixed={self._mixed_count},log={self._log_count},reject={self._reject_count},"
            f"frames={self._cap_count + self._voltage_count + self._resistance_count + self._mixed_count}"
        )
        return [
            LogRecord(
                timestamp=time.time(),
                monotonicTime=envelope.receivedMonotonicNs,
                source="host",
                channel="host",
                tag="PROTO50",
                severity="info",
                rawText=raw_text,
                parsedFields={
                    "src": envelope.source,
                    "ch": envelope.channel,
                    "cap": str(self._cap_count),
                    "volt": str(self._voltage_count),
                    "res": str(self._resistance_count),
                    "mixed": str(self._mixed_count),
                    "log": str(self._log_count),
                    "reject": str(self._reject_count),
                    "frames": str(self._cap_count + self._voltage_count + self._resistance_count + self._mixed_count),
                },
                recognised=True,
                sessionGeneration=envelope.sessionGeneration,
            )
        ]


def _normalized_envelope(envelope: TransportEnvelope) -> TransportEnvelope:
    channel = normalize_ble_channel(envelope.channel) if envelope.source == "ble" else envelope.channel
    if channel == envelope.channel:
        return envelope
    return _replace_envelope(envelope, channel, envelope.rawPayload)


def _replace_envelope(envelope: TransportEnvelope, channel: str, payload: bytes) -> TransportEnvelope:
    return TransportEnvelope(
        source=envelope.source,
        channel=channel,
        deviceId=envelope.deviceId,
        sessionGeneration=envelope.sessionGeneration,
        receivedMonotonicNs=envelope.receivedMonotonicNs,
        receivedWallTime=envelope.receivedWallTime,
        rawPayload=payload,
        remoteAddress=envelope.remoteAddress,
        metadata=dict(envelope.metadata),
        connectionGeneration=envelope.connectionGeneration,
        bootId=envelope.bootId,
        ownerToken=envelope.ownerToken,
    )


def _contains_g_fragment(payload: bytes) -> bool:
    return payload.startswith(b"G,") or b"\nG," in payload


def _looks_like_mixed_header(line: str) -> bool:
    fields = {
        item.split("=", maxsplit=1)[0].strip()
        for item in line.split(",")[1:]
        if "=" in item
    }
    geometry = {"seq", "rows", "cells", "profile"}
    canonicalIdentity = {"rgen", "rrid", "pgen", "prid"}
    legacyIdentity = {"rowsGen", "rowsRid", "profileGen", "profileRid"}
    return geometry <= fields and (canonicalIdentity <= fields or legacyIdentity <= fields)


def _embedded_frame_header(line: str) -> tuple[int, str] | None:
    candidates: list[tuple[int, str]] = []
    for marker in ("C,seq=", "V,seq=", "R,seq=", "M,seq="):
        offset = line.find(marker, 1)
        if offset > 0:
            candidates.append((offset, line[offset:]))
    for offset, header in sorted(candidates):
        tag = header.split(",", maxsplit=1)[0]
        fields = {
            item.split("=", maxsplit=1)[0].strip()
            for item in header.split(",")[1:]
            if "=" in item
        }
        common_cvr = {"seq", "ts", "rows", "cells", "n"}
        if tag == "C" and common_cvr | {"gen", "rid", "expected", "acquired", "fmt"} <= fields:
            return offset, header
        if tag in {"V", "R"} and common_cvr | {"gen", "rid", "mode", "unit", "scale", "valid", "fresh", "error", "fmt"} <= fields:
            return offset, header
        if tag == "M" and _looks_like_mixed_header(header) and {"seq", "ts", "rows", "cells", "expected", "acquired", "fmt"} <= fields:
            return offset, header
    return None


def _reset_active_frame(state: _StreamState) -> bool:
    dropped = False
    if state.activeFrameType == "C":
        dropped = state.cap.hasPendingFrame
        state.cap.reset()
    elif state.activeFrameType in {"V", "R"}:
        dropped = state.measurement.hasPendingFrame
        state.measurement.reset()
    elif state.activeFrameType == "M":
        dropped = state.mixed.hasPendingFrame
        state.mixed.reset()
    state.activeFrameType = None
    return dropped


def _field_value(line: str, name: str) -> str:
    prefix = f"{name}="
    for item in line.split(",")[1:]:
        if item.startswith(prefix):
            return item[len(prefix):]
    return ""
