from __future__ import annotations

import csv
import math
from typing import Any

from sensorarray_app.domain.models import LogCategory, normalize_row_modes

MAX_INT_TOKEN_LEN = 24
UINT32_MAX = 0xFFFFFFFF

BATTERY_TAGS = {"AB50", "ABAT", "BATD", "BATERR"}

KNOWN_LOG_TAGS = {
    "S50",
    "F50",
    "A50",
    "O50",
    "SF50",
    "TR50",
    "AB50",
    "BATERR",
    "OT50",
    "BL50",
    "I2C50",
    "ADS50",
    "ADST50",
    "ADSCHK",
    "ADSCHKSTAT",
    "ABAT",
    "BATD",
    "BAPP",
    "BATPERIOD",
    "RESSETTLE",
    "R50",
    "T50",
    "ROW50",
    "FB50",
    "P50",
    "H50",
    "HC",
    "STK50",
    "TXDROP",
    "BLECORRUPT",
    "CMDERR",
    "RST",
    "ARL",
    "ADS",
    "MODE",
    "ROWS",
    "ROWMODES",
    "STATE",
    "RCMD",
    "RAPP",
    "MACK",
    "MAPP",
    "MERR",
    "MFAULT",
    "RMACK",
    "RMAPP",
    "RMERR",
    "RACK",
    "RERR",
    "ACK",
    "ERR",
    "CMD_TX",
    "CMD_TX_FAIL",
    "BLE_RX50",
    "BLE_FRAG50",
    "PROTO50",
    "LOGTRUNC",
    "RAIL",
    "RAIL_UNAVAILABLE",
    "RAIL_REFRESH",
    "BOOT",
    "READY",
    "PROTO",
    "BUILD",
    "PERF",
    "USBSTREAM",
    "FDCISO",
    "FACK",
    "FAPP",
    "FERR",
    "CAL",
    "CALSV",
    "CALLD",
    "APP_FATAL",
    "CTRLDROP",
    # Protocol v2 (5cc4d7d) tags
    "CONFIG",
    "B20",
    "ROUTE",
    "USB",
    "USBQ",
    "SERIAL",
    "CAPS2",
    "WIFI",
    "WIFIREQ",
    "WTERM",
    "WIFIGUARD",
    "WIFIQ",
    "RECOVERY",
    "RESTART",
    "SCHED",
    "SPI",
    "SPISOURCE",
    "SPI_SWEEP",
    "FRONTENDS",
    "MEM",
    "MEMFAIL",
    "PANIC",
    "CPUOWNER",
    "SCHEDWHY",
    "BLELINK",
    "BLETX",
    "BLESVC",
    "BLEFLOW",
    "BLESNAP",
    "BLEGUARD",
    "BLELOG",
    "SNAPSRC",
    "SNAPNET",
    "ADSTIMING",
    "ADSTERM",
    "ADSFAULT",
    "ADSFAULTRAIL",
    "ADSFAULTCTX",
    "ADSFAULTREG",
    "ADSFAULTTXN",
    "CERR",
    "CMDERR_SUM",
    "BLERXERR",
    "CONFIG_TERM_DROP",
}


def parse_key_values(line: str) -> dict[str, str]:
    try:
        parts = next(csv.reader([line]))
    except csv.Error:
        parts = line.split(",")
    out: dict[str, str] = {}
    positional = 0
    for item in parts[1:]:
        text = item.strip()
        if not text:
            continue
        if "=" in text:
            key, value = text.split("=", maxsplit=1)
            out[key.strip()] = value.strip()
        else:
            out[f"arg{positional}"] = text
            positional += 1
    return out


def _severity_for_tag(tag: str) -> str:
    if (
        tag in {"ERR", "MERR", "RMERR", "RERR", "FERR", "CERR", "MFAULT", "APP_FATAL", "CMDERR", "PANIC", "MEMFAIL"}
        or tag.startswith(("ERROR", "ADSFAULT"))
    ):
        return "error"
    if tag.startswith("WARN") or tag in {
        "TXDROP",
        "CTRLDROP",
        "CONFIG_TERM_DROP",
        "WIFIGUARD",
        "BLEGUARD",
        "RAIL_UNAVAILABLE",
    }:
        return "warning"
    return "info"


def _log_category(tag: str, source: str) -> str:
    if source == "host":
        return LogCategory.HOST.value
    if tag in {"C", "V", "R", "M", "MR", "K", "B20"} or (
        len(tag) > 1 and tag[0] in {"D", "P"} and tag[1:].isdigit()
    ):
        return LogCategory.MEASUREMENT.value
    if tag in {
        "BOOT", "READY", "RST", "RMAPP", "RMERR", "MAPP", "MERR", "RAPP",
        "FAPP", "FERR", "RECOVERY", "RESTART", "PANIC", "WTERM",
    }:
        return LogCategory.LIFECYCLE.value
    if (
        tag in {
            "MFAULT",
            "APP_FATAL",
            "TXDROP",
            "CTRLDROP",
            "BLECORRUPT",
            "CMDERR",
            "CMDERR_SUM",
            "MEMFAIL",
            "BLERXERR",
            "CONFIG_TERM_DROP",
            "RAIL_UNAVAILABLE",
        }
        or "FAULT" in tag
    ):
        return LogCategory.FAULT.value
    if tag in {
        "ACK", "ERR", "RCMD", "MACK", "RMACK", "RACK", "FACK",
        "MODE", "ROWS", "ROWMODES", "CONFIG", "CAPS2", "WIFI", "WIFIREQ",
    }:
        return LogCategory.CONTROL.value
    return LogCategory.DIAGNOSTIC.value


def _row_profile(value: str | None) -> tuple[str, ...] | None:
    if value is None:
        return None
    try:
        return normalize_row_modes(value)
    except ValueError:
        return None


def _transaction_error(fields: dict[str, str]) -> str | None:
    for key in ("reason", "error", "err"):
        value = fields.get(key)
        if value is not None and value != "":
            if key == "err" and _error_is_zero(value):
                continue
            return value
    return None


def _error_is_zero(value: str | None) -> bool:
    if value is None:
        return True
    parsed = _optional_int(value)
    return parsed == 0


def _optional_bool(value: str | None) -> bool | None:
    parsed = _optional_int(value)
    if parsed is None:
        return None
    return bool(parsed)


def _optional_int(value: str | None) -> int | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or len(text) > MAX_INT_TOKEN_LEN or text.lower() in {"na", "unknown"}:
        return None
    try:
        return int(text, 0)
    except ValueError:
        return None


def _optional_uint_sentinel(value: str | None) -> int | None:
    parsed = _optional_int(value)
    if parsed is None or parsed < 0 or parsed == UINT32_MAX:
        return None
    return parsed


def _optional_float(value: str | None) -> float | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or len(text) > 32 or text.lower() in {"na", "nan", "inf", "+inf", "-inf", "infinity", "-infinity"}:
        return None
    try:
        parsed = float(text)
    except ValueError:
        return None
    return parsed if math.isfinite(parsed) else None


def _split_int_tuple(value: str | None) -> tuple[int, ...]:
    if value is None or value == "":
        return ()
    parsed = tuple(_optional_int(item) for item in str(value).split("/"))
    return tuple(int(item) for item in parsed if item is not None)


def _split_sequence_range(value: str | None) -> tuple[int | None, int | None]:
    if value is None:
        return None, None
    text = str(value).strip()
    if "-" not in text:
        parsed = _optional_int(text)
        return parsed, parsed
    start_text, end_text = text.split("-", maxsplit=1)
    return _optional_int(start_text), _optional_int(end_text)


def _split_float_tuple(value: str | None) -> tuple[float, ...]:
    if value is None or value == "":
        return ()
    parsed = tuple(_optional_float(item) for item in str(value).split("/"))
    return tuple(float(item) for item in parsed if item is not None and math.isfinite(item))


def _metric_value(value: str) -> Any:
    if "/" in value:
        parts = value.split("/")
        return tuple(_metric_value(item) for item in parts)
    integer = _optional_int(value)
    if integer is not None:
        return integer
    floating = _optional_float(value)
    if floating is not None:
        return floating
    return value


def _int(value: str | None, default: int) -> int:
    parsed = _optional_int(value)
    return default if parsed is None else parsed
