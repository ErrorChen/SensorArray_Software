from __future__ import annotations

from typing import Any

from sensorarray_app.domain.models import LogRecord, TransportEnvelope
from sensorarray_app.protocol.log_status_events import decode_status_and_telemetry_events
from sensorarray_app.protocol.log_tags_and_fields import (
    BATTERY_TAGS,
    KNOWN_LOG_TAGS,
    _log_category,
    _severity_for_tag,
    parse_key_values,
)
from sensorarray_app.protocol.log_transactions import decode_command_transaction_events


class TextLogProtocol:
    name = "TextLogProtocol"

    def feed_line(
        self,
        line: str,
        envelope: TransportEnvelope,
    ) -> list[Any]:
        tag = line.split(",", maxsplit=1)[0].strip() or "UNKNOWN"
        fields = parse_key_values(line)
        record = LogRecord(
            timestamp=envelope.receivedWallTime,
            monotonicTime=envelope.receivedMonotonicNs,
            source=envelope.source,
            channel=envelope.channel,
            tag=tag,
            severity=_severity_for_tag(tag),
            rawText=line,
            parsedFields=fields,
            recognised=tag in KNOWN_LOG_TAGS,
            sessionGeneration=envelope.sessionGeneration,
            deviceTimestamp=fields.get("ts"),
            category=_log_category(tag, envelope.source),
            connectionGeneration=envelope.connectionGeneration,
            bootId=envelope.bootId,
            ownerToken=envelope.ownerToken,
        )
        events: list[Any] = [record]
        events.extend(decode_status_and_telemetry_events(tag, fields, envelope, line))
        events.extend(decode_command_transaction_events(tag, fields, envelope, line))
        return events


__all__ = ["BATTERY_TAGS", "KNOWN_LOG_TAGS", "TextLogProtocol", "parse_key_values"]
