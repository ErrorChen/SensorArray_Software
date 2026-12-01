import { useEffect, useMemo, useState } from "react";

import type { BackendHttpClient } from "../../api/httpClient";
import type { BackendSnapshotPayload, MeasurementMode, RailTelemetry, SetupProfile } from "../../api/types";
import { appliedMeasurementMode, hasCurrentBootVoltageRail, isTransitionPending, transitionDescription } from "../../state/measurement";

type Props = {
  client: BackendHttpClient | null;
  snapshot: BackendSnapshotPayload | null;
  setupProfile: SetupProfile;
  onSetupProfileChange: (profile: SetupProfile) => void;
  onError: (message: string) => void;
};

export type MeasurementControlView = {
  appliedMode: MeasurementMode;
  pendingMode: MeasurementMode | null;
  transitionState: string;
  status: string;
  requestId: number | null;
  busy: boolean;
  error: string;
};

const modes: MeasurementMode[] = ["CAP", "VOLT", "RES"];

export function MeasurementModeControl({ client, snapshot, setupProfile, onSetupProfileChange, onError }: Props): JSX.Element {
  const [requestingMode, setRequestingMode] = useState<MeasurementMode | null>(null);
  const [applyingRail, setApplyingRail] = useState(false);
  const [localError, setLocalError] = useState("");
  const [avddDraft, setAvddDraft] = useState(() => formatRailInput(setupProfile.voltageRail.measuredAvddV));
  const [avssDraft, setAvssDraft] = useState(() => formatRailInput(setupProfile.voltageRail.measuredAvssV));

  useEffect(() => {
    setAvddDraft(formatRailInput(setupProfile.voltageRail.measuredAvddV));
    setAvssDraft(formatRailInput(setupProfile.voltageRail.measuredAvssV));
  }, [setupProfile.voltageRail.measuredAvddV, setupProfile.voltageRail.measuredAvssV]);

  useEffect(() => {
    const measurement = snapshot?.measurement;
    if (
      requestingMode &&
      measurement &&
      (measurement.pendingMode === requestingMode ||
        measurement.appliedMode === requestingMode ||
        measurement.transitionState === "error" ||
        measurement.transitionState === "timeout" ||
        measurement.transitionState === "outcome_unknown" ||
        measurement.transitionState === "resync_required" ||
        measurement.transitionState === "resync_confirmed" ||
        measurement.transitionState === "not_sent")
    ) {
      setRequestingMode(null);
    }
  }, [requestingMode, snapshot?.measurement]);

  const view = useMemo(() => measurementControlView(snapshot, requestingMode), [requestingMode, snapshot]);
  const capRestartRequired = snapshot?.fdcIsolation?.restartRequired === true;
  const authorityMode = snapshot?.configAuthority?.mode;
  const isMixedActive = authorityMode === "MIXED" || snapshot?.frame?.layout === "MIXED";
  const deviceState = snapshot?.measurement?.deviceState ?? snapshot?.configAuthority?.state;
  const isNoActiveMode = authorityMode === "NONE" || deviceState === "SAFE" || deviceState === "UNINITIALISED";
  const railMonitorUnavailable = snapshot?.device?.protocol?.railMonitorCapability === "unavailable";
  const railTelemetry = snapshot?.measurement?.railTelemetry;
  const externalRailActive = Boolean(
    snapshot?.measurement?.rail?.configured ||
      (railTelemetry?.source === "external" && railTelemetry?.valid)
  );
  const parsedAvddV = parseRailDraft(avddDraft);
  const parsedAvssV = parseRailDraft(avssDraft);
  const railDraftValid =
    parsedAvddV !== null &&
    parsedAvssV !== null &&
    parsedAvddV > 0 &&
    parsedAvssV < 0 &&
    parsedAvddV - parsedAvssV >= 3.5 &&
    parsedAvddV - parsedAvssV <= 6.0;
  const railReady = hasCurrentBootVoltageRail(snapshot);
  const coldRail = railMonitorUnavailable && !railReady;
  const inAppliedVolt = !isNoActiveMode && !isMixedActive && view.appliedMode === "VOLT";

  function updateRailDraft(nextAvdd: string, nextAvss: string): void {
    setAvddDraft(nextAvdd);
    setAvssDraft(nextAvss);
    setLocalError("");
    const avdd = parseRailDraft(nextAvdd);
    const avss = parseRailDraft(nextAvss);
    onSetupProfileChange({
      ...setupProfile,
      voltageRail: {
        measuredAvddV: avdd,
        measuredAvssV: avss
      }
    });
  }

  async function applyExternalRail(): Promise<void> {
    if (!client || view.busy || applyingRail || !railDraftValid || parsedAvddV === null || parsedAvssV === null) {
      return;
    }
    setLocalError("");
    setApplyingRail(true);
    try {
      const response = await client.configureVoltageRail({
        measuredAvddV: parsedAvddV,
        measuredAvssV: parsedAvssV
      });
      if (response.ok === false) {
        throw new Error(response.error || "Firmware rejected external rail calibration");
      }
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      setLocalError(message);
      onError(message);
    } finally {
      setApplyingRail(false);
    }
  }

  async function requestMode(mode: MeasurementMode): Promise<void> {
    if (!client || view.busy || requestingMode || applyingRail) {
      return;
    }
    if (mode === "VOLT" && coldRail) {
      setLocalError("Voltage rail is not calibrated for this boot. Select Calibrate via RES only if excitation is permitted, or apply freshly measured external rails.");
      return;
    }
    setLocalError("");
    onSetupProfileChange({
      ...setupProfile,
      acquisition: {
        ...setupProfile.acquisition,
        measurementMode: mode,
        rowModes: Array.from({ length: 8 }, () => mode)
      }
    });
    setRequestingMode(mode);
    try {
      const response = await client.setMeasurementMode({ mode });
      if (response.ok === false) {
        throw new Error(response.error || `Firmware rejected ${mode} mode`);
      }
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      setLocalError(message);
      onError(message);
      setRequestingMode(null);
    }
  }

  const displayedError = localError || view.error;
  const showsNotSupportedRailError = displayedError.includes("0x106");

  return (
    <div className="controlGroup measurementModeControl" data-testid="measurement-mode-control">
      <div className="panelHeader small">Measurement Mode</div>
      <div className="measurementApplied">
        <span>Applied mode</span>
        <strong data-testid="measurement-applied-mode">
          {isNoActiveMode ? "NONE" : isMixedActive ? "MIXED" : view.appliedMode}
        </strong>
        {view.pendingMode ? (
          <span className="measurementPending" data-testid="measurement-pending-mode">
            {"\u2192"} {view.pendingMode}
          </span>
        ) : null}
      </div>
      <div className="modeActionLabel">Set all rows:</div>
      <div className="measurementModeButtons" role="group" aria-label="Set all row measurement modes">
        {modes.map((mode) => (
          <button
            key={mode}
            className={!isMixedActive && !isNoActiveMode && view.appliedMode === mode && !view.pendingMode ? "active" : ""}
            disabled={!client || view.busy || applyingRail || requestingMode !== null || (mode === "CAP" && capRestartRequired)}
            title={mode === "CAP" && capRestartRequired ? "Restart the device to reinitialise FDC frontends before selecting CAP" : undefined}
            aria-pressed={!isMixedActive && !isNoActiveMode && view.appliedMode === mode && !view.pendingMode}
            onClick={() => void requestMode(mode)}
          >
            {mode}
          </button>
        ))}
      </div>
      {deviceState === "SAFE" ? (
        <div className="inlineError compactMessage">Device reported SAFE state (no active measurement mode). Select CAP/RES or run Recover.</div>
      ) : deviceState === "DEGRADED" || deviceState === "FAULT" ? (
        <div className="inlineError compactMessage">Device reported {deviceState} state.</div>
      ) : null}
      {snapshot?.measurement?.resyncRequired ? (
        <div className="modeOnlyNotice">Resync pending (`CONFIG?` / `STATE?`) before admitting frames.</div>
      ) : null}
      {capRestartRequired ? <div className="modeOnlyNotice">CAP is unavailable while FDC shutdown is active. Restart the device first.</div> : null}
      <div className={`measurementTransition ${displayedError ? "error" : ""}`} data-testid="measurement-transition-state">
        {requestingMode ? `Requesting ${requestingMode}\u2026` : view.status}
      </div>
      <RailTelemetryReadout telemetry={railTelemetry} />
      {railMonitorUnavailable ? (
        <div className="externalRailCalibration" data-testid="external-rail-calibration">
          <div className="modeOnlyNotice">
            {externalRailActive
              ? "External RAILCFG calibration is active."
              : railReady
                ? "Board has no isolated rail monitor; VOLT reuses the last RES monitor span, or apply external AVDD/AVSS below for higher accuracy."
                : "Board has no isolated rail monitor (railMonitor=unavailable). Run RES once or apply measured AVDD/AVSS (RAILCFG) before entering VOLT."}
          </div>
          {coldRail ? (
            <div className="modeOnlyNotice" data-testid="cold-rail-guidance">
              Rail calibration was deferred at boot to avoid energising the passive matrix. RES actively excites the connected sensors; only proceed when permitted.
              <button disabled={!client || view.busy || applyingRail || requestingMode !== null} onClick={() => {
                if (window.confirm("Calibrate in RES? This intentionally applies excitation to the connected sensor matrix. Continue only if the sensors permit it.")) void requestMode("RES");
              }}>Calibrate via RES</button>
              <div>After a valid same-boot rail measurement appears, select VOLT or apply the desired row profile.</div>
            </div>
          ) : null}
          <div className="railInputRow">
            <label>
              <span>Measured AVDD to GND (V)</span>
              <input
                type="number"
                step="0.001"
                placeholder="3.300"
                value={avddDraft}
                disabled={view.busy || applyingRail}
                onChange={(event) => updateRailDraft(event.target.value, avssDraft)}
              />
            </label>
            <label>
              <span>Measured AVSS to GND (V)</span>
              <input
                type="number"
                step="0.001"
                placeholder="-1.800"
                value={avssDraft}
                disabled={view.busy || applyingRail}
                onChange={(event) => updateRailDraft(avddDraft, event.target.value)}
              />
            </label>
          </div>
          <button
            disabled={!client || view.busy || applyingRail || !railDraftValid || inAppliedVolt}
            title={inAppliedVolt ? "Switch to CAP, RES, or SAFE before applying RAILCFG" : undefined}
            onClick={() => void applyExternalRail()}
          >
            {applyingRail ? "Applying rail calibration\u2026" : "Apply rail calibration"}
          </button>
        </div>
      ) : null}
      {displayedError ? <div className="inlineError compactMessage">{displayedError}</div> : null}
      {showsNotSupportedRailError ? (
        <div className="modeOnlyNotice">
          Error 0x106 (ESP_ERR_NOT_SUPPORTED): This board cannot sample supply rails automatically during VOLT. Run RES once or apply external AVDD/AVSS rail calibration before switching to VOLT.
        </div>
      ) : null}
    </div>
  );
}

export function RailTelemetryReadout({ telemetry }: { telemetry: RailTelemetry | undefined }): JSX.Element {
  const railSpanUv = typeof telemetry?.railSpanUv === "number" && Number.isFinite(telemetry.railSpanUv)
    ? telemetry.railSpanUv
    : null;
  const span = railSpanUv !== null
    ? `${(railSpanUv / 1_000_000).toFixed(3)} V`
    : "Rail unavailable";
  const age = telemetryAgeSeconds(telemetry);
  const staleReason = String(telemetry?.reason || "").toLowerCase();
  const retainedStale = railSpanUv !== null && telemetry?.fresh === false && (
    telemetry.valid || ["stale", "hold", "connection_stale"].includes(staleReason)
  );
  const state = telemetry?.fresh
    ? "fresh"
    : retainedStale
      ? `stale${age === null ? "" : ` ${formatAge(age)}`}`
      : telemetry?.reason || "unavailable";
  return (
    <div className="railTelemetry" data-testid="rail-telemetry">
      <div className="railTelemetryTitle">ADS analogue rail span</div>
      <strong>AVDD {"\u2212"} AVSS: {span}</strong>
      {telemetry?.valid ? <span>{state}</span> : <span>{state}</span>}
      {telemetry?.valid && telemetry.fresh && age !== null ? <span>age: {formatAge(age)}</span> : null}
      {telemetry?.source ? <span>source: {telemetry.source.replace(/_/g, " ")}</span> : null}
    </div>
  );
}

export function measurementControlView(
  snapshot: BackendSnapshotPayload | null,
  requestingMode: MeasurementMode | null = null
): MeasurementControlView {
  const appliedMode = appliedMeasurementMode(snapshot);
  const measurement = snapshot?.measurement;
  const pendingMode = measurement?.pendingMode ?? requestingMode;
  const transitionState = requestingMode ? "requested" : measurement?.transitionState ?? "applied";
  return {
    appliedMode,
    pendingMode,
    transitionState,
    status: requestingMode ? `Requesting ${requestingMode}` : transitionDescription(snapshot),
    requestId: measurement?.requestId ?? null,
    busy:
      requestingMode !== null ||
      isTransitionPending(measurement?.transitionState) ||
      isTransitionPending(measurement?.rowProfile?.transitionState),
    error: measurement?.transitionState === "error" || measurement?.transitionState === "timeout" ? measurement.error || transitionDescription(snapshot) : ""
  };
}

function telemetryAgeSeconds(telemetry: RailTelemetry | undefined): number | null {
  const value = telemetry?.ageSeconds ?? telemetry?.age;
  return typeof value === "number" && Number.isFinite(value) && value >= 0 ? value : null;
}

function formatAge(seconds: number): string {
  return seconds < 10 ? `${seconds.toFixed(1)} s` : `${Math.round(seconds)} s`;
}

function formatRailInput(value: number | null): string {
  return typeof value === "number" && Number.isFinite(value) ? String(value) : "";
}

function parseRailDraft(text: string): number | null {
  const trimmed = text.trim();
  if (!trimmed) {
    return null;
  }
  const parsed = Number(trimmed);
  return Number.isFinite(parsed) ? parsed : null;
}
