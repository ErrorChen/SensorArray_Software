from __future__ import annotations

from .frame_models import (
    CapacitanceFrame,
    ConfiguredRowModeProfile,
    MeasurementFrame,
    MixedMeasurementFrame,
    ResistanceFrame,
    RowMeasurement,
    RowMeasurementMode,
    RowModeProfile,
    VoltageFrame,
    WireMixedProfile,
    WireRowMeasurementMode,
    _bool_mask_bits,
    normalize_row_modes,
    normalize_wire_mixed_profile,
)
from .status_models import (
    AdsDiagnosticEvent,
    BatteryTelemetry,
    BootInfo,
    BuildInfo,
    CalibrationInfo,
    CommandAccepted,
    CommandApplied,
    CommandTransactionEvent,
    DiagnosticSummary,
    DisplayMode,
    FdcIsolationInfo,
    LogCategory,
    LogRecord,
    MeasurementDomain,
    ParserErrorEvent,
    PerformanceInfo,
    ProtocolInfo,
    RailTelemetry,
    ReadyInfo,
    RecoveryEvent,
    RestartEvent,
    TransportChannel,
    TransportEnvelope,
    TransportSource,
    TransportStateEvent,
    UsbStreamInfo,
)

DomainEvent = (
    CapacitanceFrame
    | MeasurementFrame
    | MixedMeasurementFrame
    | VoltageFrame
    | ResistanceFrame
    | BatteryTelemetry
    | RailTelemetry
    | BootInfo
    | ReadyInfo
    | ProtocolInfo
    | BuildInfo
    | PerformanceInfo
    | UsbStreamInfo
    | FdcIsolationInfo
    | CalibrationInfo
    | RecoveryEvent
    | RestartEvent
    | LogRecord
    | CommandAccepted
    | CommandApplied
    | CommandTransactionEvent
    | AdsDiagnosticEvent
    | TransportStateEvent
    | ParserErrorEvent
    | DiagnosticSummary
)

__all__ = [
    "AdsDiagnosticEvent",
    "BatteryTelemetry",
    "BootInfo",
    "BuildInfo",
    "CalibrationInfo",
    "CapacitanceFrame",
    "CommandAccepted",
    "CommandApplied",
    "CommandTransactionEvent",
    "ConfiguredRowModeProfile",
    "DiagnosticSummary",
    "DisplayMode",
    "DomainEvent",
    "FdcIsolationInfo",
    "LogCategory",
    "LogRecord",
    "MeasurementDomain",
    "MeasurementFrame",
    "MixedMeasurementFrame",
    "ParserErrorEvent",
    "PerformanceInfo",
    "ProtocolInfo",
    "RailTelemetry",
    "ReadyInfo",
    "RecoveryEvent",
    "ResistanceFrame",
    "RestartEvent",
    "RowMeasurement",
    "RowMeasurementMode",
    "RowModeProfile",
    "TransportChannel",
    "TransportEnvelope",
    "TransportSource",
    "TransportStateEvent",
    "UsbStreamInfo",
    "VoltageFrame",
    "WireMixedProfile",
    "WireRowMeasurementMode",
    "_bool_mask_bits",
    "normalize_row_modes",
    "normalize_wire_mixed_profile",
]
