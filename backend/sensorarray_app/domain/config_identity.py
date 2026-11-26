"""Immutable firmware configuration/identity types for protocol v2 (5cc4d7d).

Identity domains are deliberately kept apart:

* Host ``sessionGeneration`` / ``connectionGeneration`` / ``ownerToken``
  describe the host's transport lifetime and are never firmware facts.
* ``FirmwareConfigIdentity.sessionId`` is the firmware's per-boot 64-bit nonce,
  stored as a fixed 16-digit upper-case hexadecimal string so it is exact in
  Python, JSON, TypeScript and every scientific file format.
* ``mgen/mrid`` identify MODE, ``rgen/rrid`` ROWS, ``pgen/prid`` the eight-row
  profile.  Legacy ``gen/rid`` on a C frame is ROWS, on V/R it is MODE.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

U32_MAX = 0xFFFFFFFF
U32_HALF = 0x80000000
SESSION_RE = re.compile(r"^[0-9A-Fa-f]{16}$")
FIRMWARE_STATES = frozenset(
    {"UNINITIALISED", "SAFE", "CAPACITANCE", "VOLTAGE", "RESISTANCE", "TRANSITION", "RECOVERY", "DEGRADED", "FAULT"}
)
CONFIG_MODES = frozenset({"CAP", "VOLT", "RES", "MIXED", "NONE"})
PROFILE_LETTERS = {"C": "CAP", "V": "VOLT", "R": "RES"}


def normalize_firmware_session_id(value: Any) -> str:
    """Return the canonical 16-hex session or ``""`` when absent."""

    if value is None:
        return ""
    text = str(value).strip()
    if text == "":
        return ""
    if SESSION_RE.fullmatch(text) is None:
        raise ValueError("firmware session must be exactly 16 hexadecimal digits")
    return text.upper()


def u32_compare(left: int, right: int) -> int | None:
    """Modular uint32 ordering. ``None`` when the distance is ambiguous."""

    left &= U32_MAX
    right &= U32_MAX
    if left == right:
        return 0
    distance = (left - right) & U32_MAX
    if distance == U32_HALF:
        return None
    return 1 if distance < U32_HALF else -1


def u32_diff(left: int, right: int) -> int | None:
    """``left - right`` as a non-negative modular distance, else ``None``."""

    result = u32_compare(left, right)
    if result is None or result < 0:
        return None
    return (int(left) - int(right)) & U32_MAX


@dataclass(frozen=True)
class FrameIdentity:
    """The immutable identity a frame carried from the moment of acquisition."""

    session: str
    bootId: int
    revision: int
    modeGeneration: int | None = None
    modeRequestId: int | None = None
    rowsGeneration: int | None = None
    rowsRequestId: int | None = None
    profileGeneration: int | None = None
    profileRequestId: int | None = None


@dataclass(frozen=True)
class FirmwareConfigIdentity:
    sessionId: str
    bootId: int | None
    revision: int
    appliedFrameBoundary: int | None
    modeGeneration: int | None
    modeRequestId: int | None
    rowsGeneration: int | None
    rowsRequestId: int | None
    profileGeneration: int | None
    profileRequestId: int | None
    state: str
    mode: str
    rows: int
    profile: tuple[str, ...]

    @property
    def known(self) -> bool:
        return bool(self.sessionId) and int(self.revision) > 0

    def matches_frame(self, identity: FrameIdentity | None) -> bool:
        return (
            identity is not None
            and identity.session == self.sessionId
            and identity.revision == self.revision
        )


@dataclass(frozen=True)
class DomainTerminalStatus:
    terminalId: int
    outcome: str  # none | applied | rejected
    errorCode: int
    errorHex: str


@dataclass(frozen=True)
class ConfigurationSnapshotEvent:
    identity: FirmwareConfigIdentity
    stateError: int
    stateErrorHex: str
    modeTerminal: DomainTerminalStatus
    profileTerminal: DomainTerminalStatus
    rowsTerminal: DomainTerminalStatus
    sessionGeneration: int = 0
    connectionGeneration: int = 0
    ownerToken: str = ""
    source: str = ""
    receivedTime: float = 0.0
    rawText: str = ""
    rawFields: dict[str, str] | None = None


@dataclass(frozen=True)
class PreviewFrameEvent:
    """``B20,previewOnly=1`` summary. Never a complete scientific frame."""

    seq: int | None
    rows: int | None
    legacyGeneration: int | None
    legacyRequestId: int | None
    identity: FrameIdentity | None
    fields: dict[str, str]
    sourceTransport: str = ""
    sessionGeneration: int = 0
    connectionGeneration: int = 0
    ownerToken: str = ""
    rawText: str = ""
    previewOnly: bool = True


@dataclass(frozen=True)
class AdsFaultEvent:
    """One ADSFAULT* line. Missing sibling lines stay missing."""

    kind: str  # ADSFAULT | ADSFAULTRAIL | ADSFAULTCTX | ADSFAULTREG | ADSFAULTTXN
    bootId: int | None
    seq: int | None
    originalError: int | None
    cleanupError: int | None
    originalErrorName: str
    cleanupErrorName: str
    fields: dict[str, str]
    sourceTransport: str = ""
    sessionGeneration: int = 0
    connectionGeneration: int = 0
    ownerToken: str = ""
    rawText: str = ""


# ESP-IDF 5.5.5 numeric names. 0x108 is INVALID_RESPONSE, *not* a timeout.
_ESP_ERRORS = {
    0x000: "ESP_OK",
    0x101: "ESP_ERR_NO_MEM",
    0x102: "ESP_ERR_INVALID_ARG",
    0x103: "ESP_ERR_INVALID_STATE",
    0x104: "ESP_ERR_INVALID_SIZE",
    0x105: "ESP_ERR_NOT_FOUND",
    0x106: "ESP_ERR_NOT_SUPPORTED",
    0x107: "ESP_ERR_TIMEOUT",
    0x108: "ESP_ERR_INVALID_RESPONSE",
    0x109: "ESP_ERR_INVALID_CRC",
    0x10A: "ESP_ERR_INVALID_VERSION",
    0x10B: "ESP_ERR_INVALID_MAC",
}


def describe_esp_error(code: int | None) -> str:
    if code is None:
        return "unknown"
    return _ESP_ERRORS.get(int(code), f"ESP error 0x{int(code):X}")


def expand_profile(text: str) -> tuple[str, ...]:
    """CONFIG profile (always eight C/V/R letters) to CAP/VOLT/RES names."""

    compact = str(text).strip().upper()
    if len(compact) != 8 or any(char not in PROFILE_LETTERS for char in compact):
        raise ValueError("CONFIG profile must be eight C/V/R letters")
    return tuple(PROFILE_LETTERS[char] for char in compact)


__all__ = [
    "AdsFaultEvent",
    "CONFIG_MODES",
    "ConfigurationSnapshotEvent",
    "DomainTerminalStatus",
    "FIRMWARE_STATES",
    "FirmwareConfigIdentity",
    "FrameIdentity",
    "PreviewFrameEvent",
    "U32_HALF",
    "U32_MAX",
    "describe_esp_error",
    "expand_profile",
    "normalize_firmware_session_id",
    "u32_compare",
    "u32_diff",
]
