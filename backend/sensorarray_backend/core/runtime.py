from __future__ import annotations

import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Any

from sensorarray_app.app.configuration import AppConfiguration
from sensorarray_app.app.runtime import SensorArrayRuntime
from sensorarray_app.constants import APP_VERSION, DEFAULT_SERIAL_BAUD, WIFI_DEFAULT_HOST
from sensorarray_app.services.discovery_service import scan_ble, scan_wifi
from sensorarray_app.transport.serial_transport import SerialTransport

from .runtime_display import RuntimeDisplayOffsetsMixin, _finite_float
from .runtime_preferences import _LINE_ENDINGS, RuntimePreferencesMixin, _normalize_row_modes
from .runtime_session_io import RuntimeSessionIoMixin


class BackendRuntime(
    RuntimeDisplayOffsetsMixin,
    RuntimePreferencesMixin,
    RuntimeSessionIoMixin,
    SensorArrayRuntime,
):
    def __init__(self, config: AppConfiguration):
        super().__init__(config)
        self.selectedMode = "serial"
        self.serialPort = ""
        self.serialBaud = int(config.serialBaud or DEFAULT_SERIAL_BAUD)
        self.bleAddress = ""
        self.bleDeviceId = ""
        self.wifiHost = WIFI_DEFAULT_HOST
        self.wifiFallbackHost = WIFI_DEFAULT_HOST
        self.replayPath: str | None = None
        self._importedSessionActive = False
        self.replaySpeed = 1.0
        self.commandLineEnding = "lf"
        self.defaultSaveDirectory = str(Path.cwd())
        self._lastColourRanges: dict[str, tuple[float | None, float | None]] = {
            "cap_absolute": (None, None),
            "cap_delta": (None, None),
            "voltage": (None, None),
            "voltage_ground": (None, None),
            "voltage_vss_relative": (None, None),
            "voltage_rail_normalized": (None, None),
            "resistance": (None, None),
        }
        self._resolvedColourRanges = dict(self._lastColourRanges)
        self._frozenColourRanges = dict(self._lastColourRanges)
        self.preferredMeasurementMode = "CAP"
        self.preferredRowModes: tuple[str, ...] = ("CAP",) * 8
        self.preferredRows = 8
        self.autoReconnect = True
        self.resumeMeasurementAfterDeviceRestart = False
        self.preferredUsbStream = "DEVICE_DEFAULT"
        self._preferenceApplyState: dict[str, Any] = {
            "state": "IDLE",
            "reason": "",
            "targetBootId": None,
            "error": "",
            "commands": [],
        }
        self.synchronizer.onComplete = self._on_bootstrap_complete
        self.measuredAvddV: float | None = None
        self.measuredAvssV: float | None = None
        self._exportSessionId = str(uuid.uuid4())

    def set_transport_mode(self, mode: str) -> dict[str, str]:
        if mode not in {"serial", "ble", "wifi", "replay"}:
            raise ValueError("mode must be serial, ble, wifi, or replay")
        self.selectedMode = mode
        return {"mode": mode}

    def list_serial_ports(self) -> list[dict[str, str]]:
        return SerialTransport.list_ports()

    def connect_serial(self, port: str, baud: int = DEFAULT_SERIAL_BAUD, auto_reconnect: bool = True) -> None:
        if not str(port or "").strip():
            raise ValueError("serial port is required")
        self._leave_imported_session()
        self.selectedMode = "serial"
        self.serialPort = str(port).strip()
        self.serialBaud = int(baud or DEFAULT_SERIAL_BAUD)
        self.autoReconnect = bool(auto_reconnect)
        super().connect_serial(self.serialPort, self.serialBaud, self.autoReconnect)

    def connect_ble(self, address: str, device_id: str = "", auto_reconnect: bool | None = None) -> None:
        if not str(address or "").strip():
            raise ValueError("BLE address is required")
        self._leave_imported_session()
        self.selectedMode = "ble"
        self.bleAddress = str(address).strip()
        self.bleDeviceId = str(device_id or "")
        reconnect = self.autoReconnect if auto_reconnect is None else bool(auto_reconnect)
        self.autoReconnect = reconnect
        super().connect_ble(self.bleAddress, self.bleDeviceId, reconnect)

    def connect_wifi(self, host: str) -> None:
        if not str(host or "").strip():
            raise ValueError("Wi-Fi host is required")
        self._leave_imported_session()
        self.selectedMode = "wifi"
        self.wifiHost = str(host).strip()
        self.wifiFallbackHost = self.wifiHost
        super().connect_wifi(self.wifiHost)

    def open_replay(self, path: str, speed: float = 1.0) -> dict[str, Any]:
        replay_path = Path(path)
        if not replay_path.exists():
            raise FileNotFoundError(str(replay_path))
        self._leave_imported_session()
        self.replayPath = str(replay_path)
        self.replaySpeed = max(0.01, float(speed or 1.0))
        self.selectedMode = "replay"
        imported_session = self._restore_exported_session_settings(replay_path)
        return {"path": self.replayPath, "speed": self.replaySpeed, "importedSession": imported_session}

    def start_replay(self) -> None:
        if not self.replayPath:
            raise RuntimeError("no replay file is open")
        self.selectedMode = "replay"
        super().connect_replay(self.replayPath, self.replaySpeed)

    def stop_replay(self) -> None:
        if self.selectedMode == "replay":
            self.disconnect()

    def request_rows(self, rows: int) -> dict[str, Any]:
        rows = int(rows)
        if not (1 <= rows <= 8):
            raise ValueError("ROWS must be 1..8")
        self.preferredRows = rows
        transport = self.transport.status.get("transport", "none")
        if transport in {"none", "replay"}:
            self.matrixStore.set_active_rows_for_display(rows)
            self.commands.requestedRows = rows
            self.commands.activeRows = rows
            self.commands.pendingRows = None
            self._host_log("Commands", "info", f"ROWS={rows} display-only ({transport})")
            return {
                "ok": True,
                "requestedRows": rows,
                "appliedRows": rows,
                "displayOnly": True,
                "activeTransport": transport,
                "status": "display_only",
                "applied": True,
                "rows": rows,
            }
        super().request_rows(rows)
        return {
            "ok": True,
            "requestedRows": rows,
            "appliedRows": self.commands.activeRows,
            "displayOnly": False,
            "activeTransport": transport,
            "status": "sent",
            "applied": False,
            "rows": rows,
        }

    def _rail_monitor_unavailable(self) -> bool:
        protocol = self.deviceInfo.get("protocol")
        if not isinstance(protocol, dict):
            return False
        return str(protocol.get("railMonitorCapability") or "").strip().lower() == "unavailable"

    def _has_active_external_rail(self) -> bool:
        if self.commands.railConfigured:
            return True
        rail = self.telemetry.railTelemetry
        if rail is None or rail.source != "external" or not rail.valid:
            return False
        return self._has_current_boot_measured_rail()

    def _has_current_boot_measured_rail(self) -> bool:
        rail = self.telemetry.railTelemetry
        authority = self.commands.currentAuthority
        return bool(
            rail is not None and rail.valid and authority is not None and authority.known
            and rail.firmwareSession and rail.firmwareSession == authority.sessionId
            and rail.bootId is not None and rail.bootId == authority.bootId
            and rail.avddUv is not None and rail.avddUv > 0
            and rail.avssUv is not None and rail.avssUv < 0
            and 3_500_000 <= rail.avddUv - rail.avssUv <= 6_000_000
        )

    def _require_current_boot_rail(self) -> None:
        if not self._has_current_boot_measured_rail():
            raise ValueError(
                "VOLT requires current-boot rail calibration on this board. "
                "Select RES to intentionally excite the matrix and wait for a valid rail measurement, "
                "or explicitly apply measured AVDD/AVSS. No mode command was sent."
            )

    def _resolve_external_rail_uv(
        self,
        measured_avdd_v: float | None,
        measured_avss_v: float | None,
    ) -> tuple[float, float, int, int] | None:
        if measured_avdd_v is not None and measured_avss_v is not None:
            raw_avdd, raw_avss = measured_avdd_v, measured_avss_v
        else:
            return None
        avdd_v = _finite_float(raw_avdd, "measuredAvddV")
        avss_v = _finite_float(raw_avss, "measuredAvssV")
        return avdd_v, avss_v, int(round(avdd_v * 1_000_000.0)), int(round(avss_v * 1_000_000.0))

    def request_measurement_mode_api(
        self,
        mode: str,
        measured_avdd_v: float | None = None,
        measured_avss_v: float | None = None,
    ) -> dict[str, Any]:
        normalized = str(mode).strip().upper()
        normalized = {"CAPACITANCE": "CAP", "VOLTAGE": "VOLT", "RESISTANCE": "RES"}.get(normalized, normalized)
        self._guard_cap_available((normalized,))
        if (
            self._rail_monitor_unavailable()
            and normalized == "VOLT"
            and not self._has_active_external_rail()
            and not self._has_current_boot_measured_rail()
        ):
            resolved = self._resolve_external_rail_uv(measured_avdd_v, measured_avss_v)
            if resolved is not None:
                avdd_v, avss_v, avdd_uv, avss_uv = resolved
                self.measuredAvddV = avdd_v
                self.measuredAvssV = avss_v
                self.commands.request_rail(
                    avdd_uv,
                    avss_uv,
                    self.transport.send_command,
                    desired_mode="VOLT",
                )
                self._host_log(
                    "Commands",
                    "info",
                    f"RAILCFG={avdd_uv},{avss_uv} requested before MODE=VOLT (railMonitor=unavailable)",
                )
                self.preferredMeasurementMode = normalized
                return {"ok": True, "measurement": self.commands.measurement_snapshot()}
            self._require_current_boot_rail()
        # An isolated monitor or a verified current-boot measurement admits MODE directly.
        super().request_measurement_mode(normalized)
        self.preferredMeasurementMode = normalized
        return {"ok": True, "measurement": self.commands.measurement_snapshot()}

    def request_row_modes_api(
        self,
        modes: Any,
        measured_avdd_v: float | None = None,
        measured_avss_v: float | None = None,
    ) -> dict[str, Any]:
        normalized = _normalize_row_modes(modes)
        self._guard_cap_available(normalized)
        if (
            self._rail_monitor_unavailable()
            and "VOLT" in normalized
            and not self._has_active_external_rail()
            and not self._has_current_boot_measured_rail()
        ):
            resolved = self._resolve_external_rail_uv(measured_avdd_v, measured_avss_v)
            if resolved is not None:
                avdd_v, avss_v, avdd_uv, avss_uv = resolved
                self.measuredAvddV = avdd_v
                self.measuredAvssV = avss_v
                self.commands.request_rail(
                    avdd_uv,
                    avss_uv,
                    self.transport.send_command,
                    desired_row_modes=normalized,
                )
                self._host_log(
                    "Commands",
                    "info",
                    f"RAILCFG={avdd_uv},{avss_uv} requested before ROWMODES (railMonitor=unavailable)",
                )
                self.preferredRowModes = normalized
                return {
                    "ok": True,
                    "modes": list(normalized),
                    "measurement": self.commands.measurement_snapshot(),
                }
            self._require_current_boot_rail()
        super().request_row_modes(normalized)
        self.preferredRowModes = normalized
        return {
            "ok": True,
            "modes": list(normalized),
            "measurement": self.commands.measurement_snapshot(),
        }

    def row_modes_payload(self) -> dict[str, Any]:
        return {
            "ok": True,
            "modes": list(self.commands.appliedRowModes),
            "rowProfile": self.commands.measurement_snapshot()["rowProfile"],
        }

    def configure_voltage_rail(self, measured_avdd_v: float, measured_avss_v: float) -> dict[str, Any]:
        if self.commands.appliedMode == "VOLT":
            raise ValueError("Cannot apply RAILCFG while VOLT is active; switch to CAP or RES first.")
        avdd_v = _finite_float(measured_avdd_v, "measuredAvddV")
        avss_v = _finite_float(measured_avss_v, "measuredAvssV")
        avdd_uv = int(round(avdd_v * 1_000_000.0))
        avss_uv = int(round(avss_v * 1_000_000.0))
        self.measuredAvddV = avdd_v
        self.measuredAvssV = avss_v
        self.commands.request_rail(avdd_uv, avss_uv, self.transport.send_command)
        self._host_log("Commands", "info", f"RAILCFG={avdd_uv},{avss_uv} requested; waiting for RACK/RAPP")
        return {"ok": True, "measurement": self.commands.measurement_snapshot()}

    def measurement_mode_payload(self) -> dict[str, Any]:
        return {"ok": True, "measurement": self.commands.measurement_snapshot()}

    def device_status_payload(self) -> dict[str, Any]:
        return {
            "ok": True,
            "device": dict(self.deviceInfo),
            "bootstrap": self.synchronizer.snapshot(),
            "transport": dict(self.transport.status),
            "measurement": self.commands.measurement_snapshot(),
        }

    def request_usb_stream(self, mode: str) -> dict[str, Any]:
        normalized = str(mode).strip().upper()
        if normalized not in {"DEBUG", "FULL"}:
            raise ValueError("USB stream mode must be DEBUG or FULL")
        if self.transport.status.get("transport") != "serial":
            raise ValueError("USBSTREAM applies only to the Serial USB sink")
        self.commands.record_action("usb_stream", f"USBSTREAM={normalized}", normalized, self.transport.send_command)
        return {"ok": True, "requested": normalized, "usbStream": self.deviceInfo.get("usbStream")}

    def request_fdc_isolation(self, enabled: bool) -> dict[str, Any]:
        requested = "ON" if bool(enabled) else "OFF"
        current = self.deviceInfo.get("fdcIsolation") or {}
        if requested == "OFF" and current.get("restartRequired"):
            raise ValueError("Restart required to reinitialise FDC frontends")
        if requested == "ON":
            if current.get("restartRequired") or str(current.get("sd", "")).lower() == "high":
                raise ValueError("FDC shutdown is already active; restart the device before using CAP again")
            profile = tuple(self.commands.appliedRowModes)
            homogeneous_ads = (
                len(profile) == 8
                and len(set(profile)) == 1
                and profile[0] in {"VOLT", "RES"}
                and self.commands.appliedMode == profile[0]
            )
            if not self.commands.authoritativeStateKnown:
                raise ValueError("Wait for device bootstrap to confirm MODE/ROWS/ROWMODES before enabling FDC isolation")
            if self.commands.pendingMode is not None or self.commands.pendingRowModes is not None:
                raise ValueError("Wait for the current measurement transaction before enabling FDC isolation")
            if not homogeneous_ads:
                raise ValueError("FDC isolation requires an authoritative homogeneous VOLT or RES profile")
        self.commands.record_action(
            "fdc_isolation",
            f"FDCISO={requested}",
            requested,
            self.transport.send_command,
        )
        return {"ok": True, "requested": requested, "fdcIsolation": current}

    def _guard_cap_available(self, modes: tuple[str, ...]) -> None:
        current = self.deviceInfo.get("fdcIsolation") or {}
        if current.get("restartRequired") and "CAP" in modes:
            raise ValueError("CAP is unavailable while FDC shutdown is active; restart the device to reinitialise FDC frontends")

    def request_restart(self) -> dict[str, Any]:
        record = self.commands.record_action("restart", "RESTART", None, self.transport.send_command)
        return {"ok": True, "state": record.state, "message": "Restarting device when firmware accepts the request"}

    def request_recover(self, level: int | None = None) -> dict[str, Any]:
        if level is not None and int(level) not in {0, 1, 2}:
            raise ValueError("RECOVER level must be 0, 1, or 2")
        command = "RECOVER" if level is None else f"RECOVER={int(level)}"
        # Bare RECOVER is defined by the 8045 firmware contract as the full
        # level-1 recovery.  Record that effective value so the subsequent
        # RACK,level=1 can be correlated instead of being mistaken for an
        # unsolicited transaction.
        effective_level = 1 if level is None else int(level)
        record = self.commands.record_action(
            "recover", command, {"level": effective_level}, self.transport.send_command
        )
        return {"ok": True, "state": record.state, "level": level}

    def request_calibration(self, operation: str) -> dict[str, Any]:
        normalized = str(operation).strip().upper()
        if normalized not in {"SAVE", "LOAD"}:
            raise ValueError("calibration operation must be SAVE or LOAD")
        record = self.commands.record_action(
            f"calibration_{normalized.lower()}",
            f"CAL={normalized}",
            normalized,
            self.transport.send_command,
        )
        return {"ok": True, "state": record.state, "operation": normalized}

    def start_scientific_recording(self, directory: str, *, allow_reduced_stream: bool = False) -> dict[str, Any]:
        usb = self.deviceInfo.get("usbStream") or {}
        if (
            self.transport.status.get("transport") == "serial"
            and str(usb.get("mode") or "").upper() == "DEBUG"
            and not allow_reduced_stream
        ):
            return {
                "ok": False,
                "requiresConfirmation": True,
                "reason": "USB stream is DEBUG and only a subset of physical frames is received.",
                "actions": ["switch_to_full", "record_reduced_stream", "cancel"],
            }
        with self._lock:
            status = self.recorder.start(
                directory,
                {
                    "appVersion": APP_VERSION,
                    "device": self.transport.status.get("device", ""),
                    "transport": self.transport.status.get("transport", "none"),
                    "bootId": self.commands.bootId,
                    "configuredRowProfile": list(self.commands.appliedRowModes),
                },
            )
            self.record_display_operation("DISPLAY_STATE_AT_RECORDING_START")
        self._host_log("Recording", "info", f"Scientific recording started: {status['directory']}")
        return {"ok": True, "recording": status}

    def stop_scientific_recording(self) -> dict[str, Any]:
        status = self.recorder.stop()
        self._host_log("Recording", "info" if not status["error"] else "error", "Scientific recording finalized")
        return {"ok": not bool(status["error"]), "recording": status}

    def discovery_payload(self) -> dict[str, Any]:
        return {
            "bleState": self._discovery_state["ble"],
            "bleResults": list(self._ble_scan_results),
            "wifiState": self._discovery_state["wifi"],
            "wifiResults": list(self._wifi_scan_results),
        }

    def scan_ble_once(self, timeout_seconds: float = 10.0) -> list[dict[str, Any]]:
        if self._ble_scan_disabled():
            message = "BLE scan is disabled while connected; disconnect first."
            self._discovery_state["ble"] = message
            self._host_log("Discovery", "warning", message)
            raise RuntimeError(message)
        self._discovery_state["ble"] = "scanning"
        try:
            self._ble_scan_results = [asdict(item) for item in scan_ble(timeout_seconds)]
            diagnostic_error = _ble_diagnostic_error(self._ble_scan_results)
            if diagnostic_error:
                self._discovery_state["ble"] = f"failed: {diagnostic_error}"
                self._host_log("Discovery", "error", f"BLE scan failed: {diagnostic_error}")
            else:
                self._discovery_state["ble"] = f"found {len(self._ble_scan_results)} devices"
                self._host_log("Discovery", "info", f"BLE scan found {len(self._ble_scan_results)} devices")
            return list(self._ble_scan_results)
        except Exception as exc:
            self._discovery_state["ble"] = f"failed: {exc}"
            self._host_log("Discovery", "error", f"BLE scan failed: {exc}")
            raise

    def write_to_active_transport(
        self,
        text: str,
        line_ending: str = "lf",
        encoding: str = "utf-8",
        mode: str = "text",
        hex_text: str | None = None,
    ) -> dict[str, Any]:
        try:
            payload = self._encode_write_payload(text, line_ending, encoding, mode, hex_text)
            result = self.transport.write(payload)
            transport = str(result.get("transport", "unknown"))
            bytes_written = int(result.get("bytesWritten", 0))
            self.commandLineEnding = str(line_ending or "lf")
            self._host_log("Commands", "info", f"CMD_TX,mode={transport},bytes={bytes_written},ending={line_ending}")
            return {"ok": True, "transport": transport, "bytesWritten": bytes_written}
        except Exception as exc:
            transport = str(self.transport.status.get("transport", "none"))
            self._host_log("Commands", "error", f"CMD_TX_FAIL,mode={transport},error={_truncate(str(exc), 120)}")
            return {"ok": False, "error": str(exc), "transport": transport, "bytesWritten": 0}

    def scan_wifi_once(self, subnet: str | None = None) -> list[dict[str, Any]]:
        self._discovery_state["wifi"] = "discovering"
        try:
            self._wifi_scan_results = [asdict(item) for item in scan_wifi(subnet)]
            self._discovery_state["wifi"] = f"found {len(self._wifi_scan_results)} devices"
            self._host_log("Discovery", "info", f"Wi-Fi discovery found {len(self._wifi_scan_results)} candidates")
            return list(self._wifi_scan_results)
        except Exception as exc:
            self._discovery_state["wifi"] = f"failed: {exc}"
            self._host_log("Discovery", "error", f"Wi-Fi discovery failed: {exc}")
            raise

    def _ble_scan_disabled(self) -> bool:
        status = self.transport.status
        state = str(status.get("state", "DISCONNECTED")).upper()
        return status.get("transport") == "ble" and state in {"CONNECTING", "CONNECTED", "STREAMING", "RECONNECTING"}

    def _encode_write_payload(
        self,
        text: str,
        line_ending: str,
        encoding: str,
        mode: str,
        hex_text: str | None,
    ) -> bytes:
        selected_mode = str(mode or "text").lower()
        if selected_mode == "hex":
            source = hex_text if hex_text is not None else text
            try:
                return bytes.fromhex(source)
            except ValueError as exc:
                raise ValueError("invalid hex command bytes") from exc
        if selected_mode != "text":
            raise ValueError("mode must be text or hex")
        ending = _LINE_ENDINGS.get(str(line_ending or "lf").lower())
        if ending is None:
            raise ValueError("lineEnding must be lf, crlf, or none")
        try:
            return (str(text) + ending).encode(encoding or "utf-8", errors="strict")
        except LookupError as exc:
            raise ValueError(f"unknown encoding: {encoding}") from exc


def _truncate(value: str, limit: int) -> str:
    return value if len(value) <= limit else value[:limit] + "..."


def _ble_diagnostic_error(results: list[dict[str, Any]]) -> str:
    if len(results) != 1:
        return ""
    candidate = results[0]
    reason = str(candidate.get("reason") or "").strip()
    if candidate.get("address") or not candidate.get("advanced") or not reason:
        return ""
    return reason
