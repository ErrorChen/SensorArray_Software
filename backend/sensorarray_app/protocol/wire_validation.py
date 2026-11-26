"""Bounded, strict field validation shared by the C/V/R/M frame parsers.

Every integer is length- and range-checked *before* ``int()`` so an arbitrarily
long digit string can never raise ``OverflowError`` downstream.
"""

from __future__ import annotations

import re

from sensorarray_app.domain.config_identity import FrameIdentity

U32_MAX = 0xFFFFFFFF
U64_MAX = 0xFFFFFFFFFFFFFFFF
I32_MIN = -(2**31)
I32_MAX = 2**31 - 1
VALUE_MAX = 999_999_999_999  # SENSORARRAY_TEXT_MEASUREMENT_VALUE_MAX
MAX_DECIMAL_DIGITS = 20

_DECIMAL = re.compile(r"^-?[0-9]+$")
_SESSION = re.compile(r"^[0-9A-Fa-f]{16}$")
_HEX2 = re.compile(r"^[0-9A-Fa-f]{2}$")

IDENTITY_CORE = ("session", "bootId", "rev")
IDENTITY_DOMAINS = ("mgen", "mrid", "rgen", "rrid", "pgen", "prid")


class WireError(ValueError):
    """A validation failure with a stable machine-readable ``reason``."""

    def __init__(self, reason: str, detail: str):
        super().__init__(detail)
        self.reason = reason
        self.detail = detail


def strict_fields(line: str) -> dict[str, str]:
    """Split ``TAG,k=v,...`` rejecting duplicate keys and bare tokens."""

    fields: dict[str, str] = {}
    for token in line.split(",")[1:]:
        text = token.strip()
        if text == "":
            raise WireError("bad_token", "empty field token")
        if "=" not in text:
            raise WireError("bad_token", f"field without '=': {text[:24]!r}")
        key, value = text.split("=", maxsplit=1)
        key = key.strip()
        if key == "" or key in fields:
            raise WireError("duplicate_field", f"duplicate or empty field name {key!r}")
        fields[key] = value.strip()
    return fields


def bounded_int(token: str, low: int, high: int, name: str = "value") -> int:
    text = str(token).strip()
    if len(text) > MAX_DECIMAL_DIGITS + 1 or _DECIMAL.fullmatch(text) is None:
        raise WireError("bad_integer", f"{name} is not a bounded decimal integer")
    value = int(text, 10)
    if not low <= value <= high:
        raise WireError("integer_range", f"{name}={value} outside [{low}, {high}]")
    return value


def field_int(fields: dict[str, str], name: str, low: int = 0, high: int = U32_MAX) -> int:
    if name not in fields:
        raise WireError("missing_field", f"missing field {name}")
    return bounded_int(fields[name], low, high, name)


def hex_mask(fields: dict[str, str], name: str, width: int) -> int:
    if name not in fields:
        raise WireError("missing_field", f"missing field {name}")
    text = fields[name].strip()
    if re.fullmatch(rf"[0-9A-Fa-f]{{{width}}}", text) is None:
        raise WireError("bad_mask", f"{name} must be exactly {width} hex characters")
    return int(text, 16)


def optional_hex2(fields: dict[str, str], name: str) -> int:
    """Strict two-hex field (``rf/pf/sf``): missing or malformed is an error."""

    return hex_mask(fields, name, 2)


def parse_bad_tuple(value: str) -> tuple[int, int, int]:
    parts = str(value).split("/")
    if len(parts) != 3:
        raise WireError("bad_bad_field", "bad must be <stale>/<mixed>/<invalid>")
    return (
        bounded_int(parts[0], 0, 1, "bad.stale"),
        bounded_int(parts[1], 0, 1, "bad.mixed"),
        bounded_int(parts[2], 0, 64, "bad.invalid"),
    )


def cap_fixed(token: str) -> int:
    """One CAP pf6 token: signed int32 on the wire."""

    return bounded_int(token, I32_MIN, I32_MAX, "cap value")


def measurement_fixed(token: str) -> int:
    """One V/R/MR fixed-point token (µV or mΩ): ±999999999999."""

    return bounded_int(token, -VALUE_MAX, VALUE_MAX, "measurement value")


def parse_header_identity(
    fields: dict[str, str],
    *,
    kind: str,
    legacy_generation: int | None = None,
    legacy_request_id: int | None = None,
) -> FrameIdentity | None:
    """Parse the optional v2 identity extension of a C/V/R/M header.

    ``kind`` is ``C``, ``V``/``R`` or ``M``. Returns ``None`` for a legacy
    header with no extension. A partial extension is a hard error: a frame
    that claims v2 must carry all of it.
    """

    present_core = [key for key in IDENTITY_CORE if key in fields]
    domain_ext_keys = ("mgen", "mrid") if kind == "M" else IDENTITY_DOMAINS
    present_domain = [key for key in domain_ext_keys if key in fields]
    if not present_core and not present_domain:
        return None
    if len(present_core) != len(IDENTITY_CORE):
        raise WireError("identity_partial", "header carries a partial session/bootId/rev extension")
    session = fields["session"].strip()
    if _SESSION.fullmatch(session) is None:
        raise WireError("bad_session", "session must be exactly 16 hex digits")
    boot_id = field_int(fields, "bootId")
    revision = field_int(fields, "rev")
    if revision == 0:
        raise WireError("identity_unknown", "rev=0 means the identity is unknown")
    required = ("mgen", "mrid") if kind == "M" else IDENTITY_DOMAINS
    for key in required:
        if key not in fields:
            raise WireError("identity_partial", f"v2 header is missing {key}")
    values = {key: field_int(fields, key) for key in IDENTITY_DOMAINS if key in fields}
    if kind == "M":
        values["rgen"] = field_int(fields, "rgen")
        values["rrid"] = field_int(fields, "rrid")
        values["pgen"] = field_int(fields, "pgen")
        values["prid"] = field_int(fields, "prid")
    if legacy_generation is not None and legacy_request_id is not None:
        if kind == "C" and (values["rgen"], values["rrid"]) != (legacy_generation, legacy_request_id):
            raise WireError("identity_conflict", "C gen/rid must equal the ROWS pair rgen/rrid")
        if kind in {"V", "R"} and (values["mgen"], values["mrid"]) != (legacy_generation, legacy_request_id):
            raise WireError("identity_conflict", "V/R gen/rid must equal the MODE pair mgen/mrid")
    return FrameIdentity(
        session=session.upper(),
        bootId=boot_id,
        revision=revision,
        modeGeneration=values["mgen"],
        modeRequestId=values["mrid"],
        rowsGeneration=values["rgen"],
        rowsRequestId=values["rrid"],
        profileGeneration=values["pgen"],
        profileRequestId=values["prid"],
    )


def verify_trailer_identity(header: FrameIdentity | None, fields: dict[str, str]) -> None:
    """``K`` is outside the CRC, so its identity must be checked explicitly."""

    trailer_keys = [key for key in IDENTITY_CORE if key in fields]
    if header is None:
        if trailer_keys:
            raise WireError("trailer_identity_mismatch", "K carries an identity the header did not")
        return
    if len(trailer_keys) != len(IDENTITY_CORE):
        raise WireError("trailer_identity_mismatch", "K omits the session/bootId/rev identity of its header")
    session = fields["session"].strip()
    if _SESSION.fullmatch(session) is None:
        raise WireError("trailer_identity_mismatch", "K session is not 16 hex digits")
    if (
        session.upper() != header.session
        or field_int(fields, "bootId") != header.bootId
        or field_int(fields, "rev") != header.revision
    ):
        raise WireError("trailer_identity_mismatch", "K session/bootId/rev differs from its header")


__all__ = [
    "I32_MAX",
    "I32_MIN",
    "U32_MAX",
    "U64_MAX",
    "VALUE_MAX",
    "WireError",
    "bounded_int",
    "cap_fixed",
    "field_int",
    "hex_mask",
    "measurement_fixed",
    "optional_hex2",
    "parse_bad_tuple",
    "parse_header_identity",
    "strict_fields",
    "verify_trailer_identity",
]
