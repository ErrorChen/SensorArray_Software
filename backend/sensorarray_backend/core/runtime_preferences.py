from __future__ import annotations

from dataclasses import asdict
from typing import Any

from sensorarray_app.constants import APP_VERSION
from sensorarray_app.domain.models import CommandApplied, CommandTransactionEvent, UsbStreamInfo

from .runtime_display import _finite_float

_LINE_ENDINGS = {"lf": "\n", "crlf": "\r\n", "none": ""}


class RuntimePreferencesMixin:
    def update_lifecycle_settings(self, payload: dict[str, Any]) -> dict[str, Any]:
        if "autoReconnect" in payload:
            self.autoReconnect = bool(payload["autoReconnect"])
        if "resumeMeasurementAfterDeviceRestart" in payload:
            self.resumeMeasurementAfterDeviceRestart = bool(payload["resumeMeasurementAfterDeviceRestart"])
        if "preferredUsbStream" in payload:
            preference = str(payload["preferredUsbStream"] or "DEVICE_DEFAULT").strip().upper()
            if preference not in {"DEVICE_DEFAULT", "DEBUG", "FULL"}:
                raise ValueError("preferredUsbStream must be DEVICE_DEFAULT, DEBUG, or FULL")
            self.preferredUsbStream = preference
        return {"ok": True, "lifecycle": self.lifecycle_settings_payload()}

    def lifecycle_settings_payload(self) -> dict[str, Any]:
        return {
            "autoReconnect": self.autoReconnect,
            "resumeMeasurementAfterDeviceRestart": self.resumeMeasurementAfterDeviceRestart,
            "preferredUsbStream": self.preferredUsbStream,
            "preferenceApply": dict(self._preferenceApplyState),
        }

    def setup_profile_payload(self) -> dict[str, Any]:
        return {
            "schemaVersion": 3,
            "appVersion": APP_VERSION,
            "transport": {
                "mode": self.selectedMode,
                "serial": {"port": self.serialPort, "baud": self.serialBaud},
                "wifi": {"host": self.wifiHost, "fallbackHost": self.wifiFallbackHost},
                "ble": {"address": self.bleAddress, "deviceId": self.bleDeviceId},
                "replay": {"path": self.replayPath or "", "speed": self.replaySpeed},
            },
            "acquisition": {
                "rows": self.preferredRows,
                "measurementMode": self.preferredMeasurementMode,
                "rowModes": list(self.preferredRowModes),
            },
            "voltageRail": {
                "measuredAvddV": self.measuredAvddV,
                "measuredAvssV": self.measuredAvssV,
            },
            "display": {
                "displayMode": self.ui.displayMode.value,
                "measurementDomain": self.ui.measurementDomain,
                "showCellText": self.ui.cellText,
                "pauseDisplay": self.ui.paused,
                "freezeColor": self.ui.freezeColor,
                "unitMode": self.ui.unitMode,
                "voltageReference": self.ui.voltageReference,
                "circuitOffsetPf": self.ui.circuitOffsetPf,
                "trendLatestN": self.ui.trendLatestN,
            },
            "offsetsPf": self.offsets_payload(),
            "lifecycle": {
                "autoReconnect": self.autoReconnect,
                "resumeMeasurementAfterDeviceRestart": self.resumeMeasurementAfterDeviceRestart,
                "preferredUsbStream": self.preferredUsbStream,
            },
            "command": {"lineEnding": self.commandLineEnding},
            "paths": {"defaultSaveDirectory": self.defaultSaveDirectory},
        }

    def apply_setup_profile(self, payload: dict[str, Any]) -> dict[str, Any]:
        warnings: list[str] = []
        if int(payload.get("schemaVersion", 1)) not in {1, 2, 3}:
            raise ValueError("unsupported setup profile schemaVersion")
        transport = payload.get("transport") if isinstance(payload.get("transport"), dict) else {}
        serial = transport.get("serial") if isinstance(transport.get("serial"), dict) else {}
        wifi = transport.get("wifi") if isinstance(transport.get("wifi"), dict) else {}
        ble = transport.get("ble") if isinstance(transport.get("ble"), dict) else {}
        replay = transport.get("replay") if isinstance(transport.get("replay"), dict) else {}
        if "mode" in transport and transport["mode"]:
            self.set_transport_mode(str(transport["mode"]))
        if "port" in serial:
            self.serialPort = str(serial.get("port") or "")
        if "baud" in serial:
            baud = int(serial.get("baud") or 0)
            if baud <= 0:
                raise ValueError("transport.serial.baud must be positive")
            self.serialBaud = baud
        if "host" in wifi:
            self.wifiHost = str(wifi.get("host") or "")
        if "fallbackHost" in wifi:
            self.wifiFallbackHost = str(wifi.get("fallbackHost") or "")
        if "address" in ble:
            self.bleAddress = str(ble.get("address") or "")
        if "deviceId" in ble:
            self.bleDeviceId = str(ble.get("deviceId") or "")
        if "path" in replay:
            self.replayPath = str(replay.get("path") or "") or None
        if "speed" in replay:
            self.replaySpeed = max(0.01, float(replay.get("speed") or 1.0))
        display = payload.get("display") if isinstance(payload.get("display"), dict) else {}
        if display:
            self.update_display_settings(display)
            if "trendLatestN" in display and display["trendLatestN"] is not None:
                latest_n = int(display["trendLatestN"])
                self.ui.trendLatestN = 0 if latest_n <= 0 else latest_n
        offsets = payload.get("offsetsPf")
        if offsets is not None:
            self.set_offsets_bulk(offsets)
        command = payload.get("command") if isinstance(payload.get("command"), dict) else {}
        if "lineEnding" in command:
            ending = str(command.get("lineEnding") or "lf")
            if ending not in _LINE_ENDINGS:
                raise ValueError("command.lineEnding must be lf, crlf, or none")
            self.commandLineEnding = ending
        paths = payload.get("paths") if isinstance(payload.get("paths"), dict) else {}
        if "defaultSaveDirectory" in paths:
            directory = str(paths.get("defaultSaveDirectory") or "").strip()
            if not directory:
                raise ValueError("paths.defaultSaveDirectory must not be empty")
            self.defaultSaveDirectory = directory
        lifecycle = payload.get("lifecycle") if isinstance(payload.get("lifecycle"), dict) else {}
        if lifecycle:
            self.update_lifecycle_settings(lifecycle)
        acquisition = payload.get("acquisition") if isinstance(payload.get("acquisition"), dict) else {}
        if "measurementMode" in acquisition:
            requested_mode = str(acquisition.get("measurementMode") or "CAP").upper()
            if requested_mode not in {"CAP", "VOLT", "RES"}:
                raise ValueError("acquisition.measurementMode must be CAP, VOLT, or RES")
            self.preferredMeasurementMode = requested_mode
        row_modes = acquisition.get("rowModes")
        if row_modes is None:
            row_modes = [self.preferredMeasurementMode] * 8
        normalized_row_modes = _normalize_row_modes(row_modes)
        self.preferredRowModes = normalized_row_modes
        voltage_rail = payload.get("voltageRail") if isinstance(payload.get("voltageRail"), dict) else {}
        if voltage_rail.get("measuredAvddV") is not None:
            self.measuredAvddV = _finite_float(voltage_rail["measuredAvddV"], "voltageRail.measuredAvddV")
        if voltage_rail.get("measuredAvssV") is not None:
            self.measuredAvssV = _finite_float(voltage_rail["measuredAvssV"], "voltageRail.measuredAvssV")
        if "rows" in acquisition:
            rows = int(acquisition.get("rows") or 0)
            if not (1 <= rows <= 8):
                raise ValueError("acquisition.rows must be 1..8")
            self.preferredRows = rows
        active_transport = str(self.transport.status.get("transport", "none"))
        if active_transport in {"serial", "ble", "wifi"}:
            self._start_preference_apply(
                "explicit_setup_profile",
                restore_measurement=True,
                target_boot_id=self.commands.bootId,
            )
            if self._preferenceApplyState["state"] == "WAITING_BOOTSTRAP":
                warnings.append("measurement preferences stored and will apply in order after bootstrap")
        else:
            self.matrixStore.set_active_rows_for_display(self.preferredRows)
            self.commands.requestedRows = self.preferredRows
            self.commands.activeRows = self.preferredRows
            self.commands.pendingRows = None
        return {"ok": True, "profile": self.setup_profile_payload(), "warnings": warnings}

    def _on_bootstrap_complete(self, _status: Any) -> None:
        transition = self.lastBootTransition
        boot_id = self.commands.bootId
        existing_target = self._preferenceApplyState.get("targetBootId")
        pending_explicit = self._preferenceApplyState.get("reason") == "explicit_setup_profile" and (
            self._preferenceApplyState.get("state") == "WAITING_BOOTSTRAP"
        )
        interrupted_apply = (
            existing_target is not None
            and existing_target == boot_id
            and self._preferenceApplyState.get("state") not in {"COMPLETE", "DISABLED", "IDLE"}
        )
        if pending_explicit:
            self._preferenceApplyState["targetBootId"] = boot_id
            self._preferenceApplyState["state"] = "READY"
            self._advance_preference_apply()
            return
        if transition.get("bootChanged") and self.resumeMeasurementAfterDeviceRestart:
            self._start_preference_apply("device_reboot", restore_measurement=True, target_boot_id=boot_id)
            return
        if interrupted_apply:
            self._preferenceApplyState["state"] = "READY"
            self._advance_preference_apply()
            return
        if transition.get("bootChanged") and not self.resumeMeasurementAfterDeviceRestart:
            self._preferenceApplyState = {
                "state": "DISABLED",
                "reason": "resume_after_device_restart_disabled",
                "targetBootId": boot_id,
                "restoreMeasurement": False,
                "error": "",
                "commands": [],
            }
        if self._should_apply_usb_stream_preference():
            self._start_preference_apply("safe_usb_preference", restore_measurement=False, target_boot_id=boot_id)

    def _is_otg_usb_firmware(self) -> bool:
        proto = self.synchronizer.protocol
        if proto is not None and proto.usbBackendCapability in {"usb_cdc_data_v1", "usb_vendor_bulk_v1"}:
            return True
        current_usb = (
            asdict(self.synchronizer.usbStream)
            if self.synchronizer.usbStream is not None
            else (self.deviceInfo.get("usbStream") or {})
        )
        raw_fields = current_usb.get("rawFields") or {}
        if str(raw_fields.get("scope", "")).lower() == "otg_data":
            return True
        return str(current_usb.get("mode", "")).upper() in {"CDC", "BULK"}

    def _should_apply_usb_stream_preference(self) -> bool:
        if self.preferredUsbStream == "DEVICE_DEFAULT" or self.synchronizer.status.source != "serial":
            return False
        return not self._is_otg_usb_firmware()

    def _start_preference_apply(
        self,
        reason: str,
        *,
        restore_measurement: bool,
        target_boot_id: int | None = None,
    ) -> None:
        self._preferenceApplyState = {
            "state": "READY",
            "reason": str(reason),
            "targetBootId": self.commands.bootId if target_boot_id is None else target_boot_id,
            "restoreMeasurement": bool(restore_measurement),
            "error": "",
            "commands": [],
        }
        self._advance_preference_apply()

    def _advance_preference_apply(self) -> None:
        state = str(self._preferenceApplyState.get("state", "IDLE"))
        if state in {"IDLE", "DISABLED", "COMPLETE", "ERROR"}:
            return
        if self.synchronizer.status.state != "SYNCED" or not self.commands.authoritativeStateKnown:
            self._preferenceApplyState["state"] = "WAITING_BOOTSTRAP"
            return
        if (
            self.commands.pendingRows is not None
            or self.commands.pendingRowModes is not None
            or self.commands.pendingMode is not None
        ):
            self._preferenceApplyState["state"] = "WAITING_TRANSACTION"
            return
        try:
            if self._preferenceApplyState.get("restoreMeasurement"):
                if self.commands.activeRows != self.preferredRows:
                    self.request_rows(self.preferredRows)
                    self._preferenceApplyState["state"] = "WAITING_ROWS"
                    self._preferenceApplyState["commands"].append(f"ROWS={self.preferredRows}")
                    return
                if tuple(self.commands.appliedRowModes) != tuple(self.preferredRowModes):
                    encoded = "".join({"CAP": "C", "VOLT": "V", "RES": "R"}[mode] for mode in self.preferredRowModes)
                    self.request_row_modes_api(self.preferredRowModes)
                    self._preferenceApplyState["state"] = "WAITING_ROW_MODES"
                    self._preferenceApplyState["commands"].append(f"ROWMODES={encoded}")
                    return
            if self._should_apply_usb_stream_preference():
                current_usb = (
                    asdict(self.synchronizer.usbStream)
                    if self.synchronizer.usbStream is not None
                    else (self.deviceInfo.get("usbStream") or {})
                )
                if str(current_usb.get("mode", "")).upper() != self.preferredUsbStream:
                    self.request_usb_stream(self.preferredUsbStream)
                    self._preferenceApplyState["state"] = "WAITING_USB_STREAM"
                    self._preferenceApplyState["commands"].append(f"USBSTREAM={self.preferredUsbStream}")
                    return
            self._preferenceApplyState["state"] = "COMPLETE"
        except Exception as exc:
            self._preferenceApplyState["state"] = "ERROR"
            self._preferenceApplyState["error"] = str(exc)
            self._host_log("Preferences", "error", f"Ordered preference restore failed: {exc}")

    def _after_configuration_event(self, event: Any) -> None:
        state = str(self._preferenceApplyState.get("state", "IDLE"))
        if state in {"IDLE", "DISABLED", "COMPLETE", "ERROR", "WAITING_BOOTSTRAP"}:
            return
        if isinstance(event, UsbStreamInfo):
            if state != "WAITING_USB_STREAM" or event.mode != self.preferredUsbStream:
                return
            self._advance_preference_apply()
            return
        if isinstance(event, CommandTransactionEvent):
            if str(event.phase).lower() in {"failed", "rejected", "error"} and str(event.commandType).lower() in {
                "rows", "row_modes", "mode", "usb_stream"
            }:
                self._preferenceApplyState["state"] = "ERROR"
                self._preferenceApplyState["error"] = str(event.error or event.state or "firmware rejected preference")
                return
            if str(event.phase).lower() != "applied":
                return
        elif not isinstance(event, CommandApplied):
            return
        self._advance_preference_apply()


def _normalize_row_modes(modes: Any) -> tuple[str, ...]:
    aliases = {"CAPACITANCE": "CAP", "VOLTAGE": "VOLT", "RESISTANCE": "RES"}
    if isinstance(modes, str):
        compact = modes.strip().upper()
        if len(compact) != 8 or not set(compact) <= {"C", "V", "R"}:
            raise ValueError("modes must contain exactly 8 CAP, VOLT, or RES entries")
        modes = [{"C": "CAP", "V": "VOLT", "R": "RES"}[value] for value in compact]
    try:
        normalized = tuple(aliases.get(str(mode).strip().upper(), str(mode).strip().upper()) for mode in modes)
    except TypeError as exc:
        raise ValueError("modes must contain exactly 8 CAP, VOLT, or RES entries") from exc
    if len(normalized) != 8 or any(mode not in {"CAP", "VOLT", "RES"} for mode in normalized):
        raise ValueError("modes must contain exactly 8 CAP, VOLT, or RES entries")
    return normalized
