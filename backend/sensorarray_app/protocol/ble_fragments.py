from __future__ import annotations

from dataclasses import dataclass, field

from sensorarray_app.protocol.crc import crc32_reflected

MAX_MESSAGE_BYTES = 2304
MAX_CONCURRENT_MESSAGES = 64
MAX_TOTAL_BUFFERED_BYTES = 131_072
MAX_FRAGMENT_COUNT = 256

_CHANNEL_ALIASES = {
    "data": "data",
    "d": "data",
    "cap": "data",
    "caps": "data",
    "c": "data",
    "capacitance": "data",
    "log": "log",
    "logs": "log",
    "l": "log",
    "ctrl": "ctrl",
    "control": "ctrl",
    "cmd": "ctrl",
    "command": "ctrl",
}


def normalize_ble_channel(channel: str | None, fallback: str = "data") -> str:
    """Normalize firmware BLE channel shorthands without hiding unknown values."""

    text = str(channel or "").strip()
    if not text:
        return normalize_ble_channel(fallback, "data")
    return _CHANNEL_ALIASES.get(text.lower(), text)


@dataclass
class FragmentStats:
    received: int = 0
    duplicate: int = 0
    missing: int = 0
    timeout: int = 0
    reassembled: int = 0
    crcFailure: int = 0
    lengthFailure: int = 0
    unknownChannel: int = 0
    drops: int = 0


@dataclass
class _Message:
    scope: tuple[str, int, str, int]
    channel: str
    messageId: int
    fragmentCount: int
    messageLen: int
    messageCrc32: int
    firstSeenNs: int
    fragments: dict[int, bytes] = field(default_factory=dict)
    totalBytes: int = 0


class BleFragmentReassembler:
    """Bounded, epoch-isolated BLE G-fragment reassembler."""

    def __init__(self, timeout_ns: int = 2_000_000_000):
        self.timeout_ns = int(timeout_ns)
        self._messages: dict[tuple[str, int, str, int], _Message] = {}
        self._totalBufferedBytes = 0
        self.stats = FragmentStats()

    def feed(
        self,
        channel: str,
        payload: bytes,
        now_ns: int,
        *,
        owner_token: str = "",
        connection_generation: int = 0,
    ) -> list[tuple[str, bytes]]:
        self.expire(now_ns)
        input_channel = normalize_ble_channel(channel)
        output: list[tuple[str, bytes]] = []
        offset = 0
        while offset < len(payload):
            if payload.startswith(b"G,", offset):
                next_offset, assembled = self._feed_fragment(
                    input_channel,
                    payload,
                    offset,
                    now_ns,
                    owner_token=owner_token,
                    connection_generation=connection_generation,
                )
                offset = next_offset
                output.extend(assembled)
                continue
            next_fragment = payload.find(b"\nG,", offset)
            if next_fragment < 0:
                raw_payload = payload[offset:]
                offset = len(payload)
            else:
                raw_payload = payload[offset : next_fragment + 1]
                offset = next_fragment + 1
            if raw_payload:
                output.append((input_channel, raw_payload))
        return output

    def expire(self, now_ns: int) -> int:
        expired = [key for key, msg in self._messages.items() if now_ns - msg.firstSeenNs > self.timeout_ns]
        for key in expired:
            msg = self._messages.pop(key)
            self._totalBufferedBytes = max(0, self._totalBufferedBytes - msg.totalBytes)
            self.stats.timeout += 1
            self.stats.drops += 1
        return len(expired)

    def reset(self) -> None:
        """Discard partial messages at a transport-session boundary."""

        self._messages.clear()
        self._totalBufferedBytes = 0

    def _drop_message(self, key: tuple[str, int, str, int]) -> None:
        msg = self._messages.pop(key, None)
        if msg is not None:
            self._totalBufferedBytes = max(0, self._totalBufferedBytes - msg.totalBytes)
            self.stats.drops += 1

    def _evict_oldest(self) -> None:
        if not self._messages:
            return
        oldest_key = min(self._messages, key=lambda item: self._messages[item].firstSeenNs)
        self._drop_message(oldest_key)

    def _feed_fragment(
        self,
        input_channel: str,
        payload: bytes,
        offset: int,
        now_ns: int,
        *,
        owner_token: str,
        connection_generation: int,
    ) -> tuple[int, list[tuple[str, bytes]]]:
        header_end = payload.find(b"\n", offset)
        if header_end < 0:
            self.stats.lengthFailure += 1
            return len(payload), []
        header = payload[offset:header_end]
        try:
            parts = header.decode("ascii", errors="strict").split(",")
            raw_channel = parts[1] if len(parts) > 1 else ""
            frag_channel = normalize_ble_channel(raw_channel, input_channel)
            if raw_channel and frag_channel == raw_channel and frag_channel not in {"data", "log", "ctrl"}:
                self.stats.unknownChannel += 1
            mid = int(parts[2], 0)
            index = int(parts[3], 0)
            count = int(parts[4], 0)
            payload_len = int(parts[5], 0)
            message_len = int(parts[6], 0)
            message_crc = int(parts[7], 16)
        except (UnicodeDecodeError, IndexError, ValueError):
            self.stats.lengthFailure += 1
            return header_end + 1, []
        body_start = header_end + 1
        body_end = body_start + payload_len
        if (
            payload_len < 0
            or payload_len > MAX_MESSAGE_BYTES
            or body_end > len(payload)
            or message_len <= 0
            or message_len > MAX_MESSAGE_BYTES
            or count <= 0
            or count > MAX_FRAGMENT_COUNT
            or index < 0
            or index >= count
        ):
            self.stats.lengthFailure += 1
            return min(len(payload), max(header_end + 1, body_end)), []

        body = payload[body_start:body_end]
        key = (owner_token, int(connection_generation), frag_channel, mid)
        message = self._messages.get(key)
        if message is None:
            while len(self._messages) >= MAX_CONCURRENT_MESSAGES:
                self._evict_oldest()
            message = _Message(key, frag_channel, mid, count, message_len, message_crc, now_ns)
            self._messages[key] = message
        if (
            message.fragmentCount != count
            or message.messageLen != message_len
            or message.messageCrc32 != message_crc
        ):
            self.stats.lengthFailure += 1
            self._drop_message(key)
            return body_end, []
        if index in message.fragments:
            if message.fragments[index] != body:
                self.stats.lengthFailure += 1
                self._drop_message(key)
                return body_end, []
            self.stats.duplicate += 1
            return body_end, []
        if message.totalBytes + len(body) > MAX_MESSAGE_BYTES:
            self.stats.lengthFailure += 1
            self._drop_message(key)
            return body_end, []
        while self._totalBufferedBytes + len(body) > MAX_TOTAL_BUFFERED_BYTES and self._messages:
            if len(self._messages) == 1 and key in self._messages:
                self._drop_message(key)
                return body_end, []
            self._evict_oldest()
        if key not in self._messages:
            return body_end, []

        self.stats.received += 1
        message.fragments[index] = body
        message.totalBytes += len(body)
        self._totalBufferedBytes += len(body)
        if len(message.fragments) != message.fragmentCount:
            return body_end, []
        missing = [idx for idx in range(message.fragmentCount) if idx not in message.fragments]
        if missing:
            self.stats.missing += 1
            self._drop_message(key)
            return body_end, []
        assembled = b"".join(message.fragments[idx] for idx in range(message.fragmentCount))
        self._messages.pop(key, None)
        self._totalBufferedBytes = max(0, self._totalBufferedBytes - message.totalBytes)
        if len(assembled) != message.messageLen:
            self.stats.lengthFailure += 1
            return body_end, []
        if crc32_reflected(assembled) != message.messageCrc32:
            self.stats.crcFailure += 1
            return body_end, []
        self.stats.reassembled += 1
        return body_end, [(message.channel, assembled)]
