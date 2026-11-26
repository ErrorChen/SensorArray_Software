from __future__ import annotations

import binascii
import struct
import time

import numpy as np

from sensorarray_app.domain.models import ParserErrorEvent, TransportEnvelope, VoltageFrame

MAGIC_U32 = 0x31434153
MAGIC_BYTES = b"SAC1"
VERSION = 1
FRAME_TYPE_VOLTAGE_COMPACT = 0x1261
FRAME_TYPE_NAME = "FAST_BINARY"
FMT = "<IHHIQIIIIHHQ64iBBHI"
FRAME_SIZE = struct.calcsize(FMT)
MAGIC_TIMEOUT_NS = 500_000_000


class LegacyFastBinaryVoltageProtocol:
    name = "LegacyFastBinaryVoltageProtocol"

    def __init__(self):
        self._buffer = bytearray()
        self._lastAttemptNs = 0
        self.frames = 0
        self.crcFailures = 0
        self.resyncs = 0
        self.droppedFrames = 0

    def has_active_magic(self, now_ns: int | None = None) -> bool:
        if not self._buffer:
            return False
        if now_ns is not None and self._lastAttemptNs and now_ns - self._lastAttemptNs > MAGIC_TIMEOUT_NS:
            self.reset()
            return False
        if self._buffer.startswith(MAGIC_BYTES):
            return True
        # Partial trailing prefix (1..3 bytes of SAC1) is only kept briefly; never arbitrary garbage.
        return any(self._buffer == MAGIC_BYTES[:length] for length in range(1, len(MAGIC_BYTES)))

    def reset(self) -> None:
        self._buffer.clear()
        self._lastAttemptNs = 0

    def feed(self, envelope: TransportEnvelope) -> list[VoltageFrame | ParserErrorEvent]:
        events: list[VoltageFrame | ParserErrorEvent] = []
        now_ns = envelope.receivedMonotonicNs or time.monotonic_ns()
        if self._lastAttemptNs and now_ns - self._lastAttemptNs > MAGIC_TIMEOUT_NS:
            self.reset()
        self._lastAttemptNs = now_ns
        self._buffer.extend(envelope.rawPayload)
        if len(self._buffer) > FRAME_SIZE * 4 and MAGIC_BYTES not in self._buffer:
            self.droppedFrames += len(self._buffer)
            self.reset()
            return [self._error(envelope, "resync_overflow", "discarded excess non-magic binary bytes")]
        while True:
            index = self._buffer.find(MAGIC_BYTES)
            if index < 0:
                trailing_prefix = 0
                for prefix_len in range(len(MAGIC_BYTES) - 1, 0, -1):
                    if bytes(self._buffer[-prefix_len:]) == MAGIC_BYTES[:prefix_len]:
                        trailing_prefix = prefix_len
                        break
                discard = len(self._buffer) - trailing_prefix
                if discard > 0:
                    self.droppedFrames += discard
                    del self._buffer[:discard]
                if not self._buffer:
                    self._lastAttemptNs = 0
                break
            if index > 0:
                self.resyncs += 1
                del self._buffer[:index]
            if len(self._buffer) < FRAME_SIZE:
                break
            raw = bytes(self._buffer[:FRAME_SIZE])
            parsed = self._parse_one(raw, envelope)
            if isinstance(parsed, ParserErrorEvent):
                events.append(parsed)
                del self._buffer[:1]
            else:
                events.append(parsed)
                del self._buffer[:FRAME_SIZE]
                self._lastAttemptNs = now_ns if self._buffer else 0
        return events

    def _parse_one(self, raw: bytes, envelope: TransportEnvelope) -> VoltageFrame | ParserErrorEvent:
        try:
            fields = struct.unpack(FMT, raw)
        except struct.error as exc:
            return self._error(envelope, "struct", str(exc))
        magic, version, frame_type = fields[0], fields[1], fields[2]
        crc_expected = int(fields[-1])
        crc_actual = binascii.crc32(raw[: FRAME_SIZE - 4]) & 0xFFFFFFFF
        if magic != MAGIC_U32:
            return self._error(envelope, "magic", f"bad magic 0x{magic:08X}")
        if version != VERSION or frame_type != FRAME_TYPE_VOLTAGE_COMPACT:
            return self._error(envelope, "version", "unsupported legacy binary frame")
        if crc_actual != crc_expected:
            self.crcFailures += 1
            return self._error(envelope, "crc", f"crc 0x{crc_expected:08X} != 0x{crc_actual:08X}")
        self.frames += 1
        valid_mask_int = int(fields[11])
        valid = np.array([bool((valid_mask_int >> index) & 1) for index in range(64)], dtype=bool)
        values = np.asarray(fields[12:76], dtype=np.float64)
        values[~valid] = np.nan
        return VoltageFrame(
            seq=int(fields[3]),
            timestampUs=int(fields[4]),
            durationUs=int(fields[5]),
            valuesUv=values,
            validMask=valid,
            sourceTransport=envelope.source,
            sessionGeneration=envelope.sessionGeneration,
            receivedTime=envelope.receivedWallTime,
            droppedFrames=int(fields[9]),
            outputDecimatedFrames=int(fields[10]),
            crc32Frame=crc_expected,
            crc32Computed=crc_actual,
        )

    def _error(self, envelope: TransportEnvelope, reason: str, detail: str) -> ParserErrorEvent:
        return ParserErrorEvent(
            source=envelope.source,
            channel=envelope.channel,
            reason=f"legacy_binary_{reason}",
            detail=detail,
            sessionGeneration=envelope.sessionGeneration,
        )
